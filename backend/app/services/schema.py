import threading

from ..config import settings
from .database import connect_database


_schema_lock = threading.Lock()
_schema_ready = False


def ensure_center_schema():
    """Create or extend the center tables used by the master-center dashboard."""
    global _schema_ready
    if _schema_ready:
        return

    with _schema_lock:
        if _schema_ready:
            return

        with connect_database() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS exam_centers (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    code TEXT NOT NULL UNIQUE,
                    parent_center_id INTEGER,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    registration_status TEXT NOT NULL DEFAULT 'APPROVED',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            conn.execute(
                "ALTER TABLE exam_centers ADD COLUMN IF NOT EXISTS parent_center_id INTEGER"
            )
            conn.execute(
                "ALTER TABLE exam_centers ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"
            )
            conn.execute(
                "ALTER TABLE exam_centers ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE"
            )
            conn.execute(
                "ALTER TABLE exam_centers ADD COLUMN IF NOT EXISTS registration_status TEXT NOT NULL DEFAULT 'APPROVED'"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id SERIAL PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL,
                    center_id INTEGER REFERENCES exam_centers(id),
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    face_embedding JSONB
                )
                """
            )
            conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS center_id INTEGER"
            )
            conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'CENTER_OFFICER'"
            )
            conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE"
            )
            conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS face_embedding JSONB"
            )
            role_check = conn.execute(
                """
                SELECT pg_get_constraintdef(oid)
                FROM pg_constraint
                WHERE conrelid = 'users'::regclass
                  AND conname = 'users_role_check'
                """
            ).fetchone()
            if role_check:
                check_definition = role_check[0]
                if "role = 'MASTER_CENTER'" not in check_definition:
                    if not check_definition.startswith("CHECK (") or not check_definition.endswith(")"):
                        raise RuntimeError("Could not safely extend the users_role_check constraint.")
                    existing_predicate = check_definition[7:-1]
                    conn.execute("ALTER TABLE users DROP CONSTRAINT users_role_check")
                    conn.execute(
                        "ALTER TABLE users ADD CONSTRAINT users_role_check "
                        f"CHECK (role = 'MASTER_CENTER' OR ({existing_predicate}))"
                    )
            else:
                conn.execute(
                    """
                    ALTER TABLE users ADD CONSTRAINT users_role_check
                    CHECK (role IN ('CONTROLLER', 'CENTER_OFFICER', 'MASTER_CENTER'))
                    """
                )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_assignments (
                    id BIGSERIAL PRIMARY KEY,
                    paper_id TEXT NOT NULL,
                    center_id INTEGER NOT NULL REFERENCES exam_centers(id),
                    release_at TIMESTAMPTZ NOT NULL,
                    status TEXT NOT NULL DEFAULT 'SCHEDULED',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            conn.execute(
                "ALTER TABLE paper_assignments ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"
            )
            conn.execute(
                "ALTER TABLE paper_assignments ADD COLUMN IF NOT EXISTS release_at TIMESTAMPTZ"
            )
            conn.execute(
                "ALTER TABLE paper_assignments ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'SCHEDULED'"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS paper_assignments_center_idx ON paper_assignments(center_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS paper_assignments_paper_idx ON paper_assignments(paper_id)"
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS login_risk_events (
                    event_id BIGSERIAL PRIMARY KEY,
                    actor_hash CHAR(64) NOT NULL,
                    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                    ip_address INET NOT NULL,
                    outcome TEXT NOT NULL CHECK (outcome IN ('SUCCESS', 'FAILURE', 'RISK_DENIED')),
                    risk_score INTEGER NOT NULL CHECK (risk_score BETWEEN 0 AND 100),
                    risk_level TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )"""
            )
            conn.execute("CREATE INDEX IF NOT EXISTS login_risk_actor_time_idx ON login_risk_events(actor_hash, created_at DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS login_risk_ip_time_idx ON login_risk_events(ip_address, created_at DESC)")
            conn.execute(
                "ALTER TABLE login_risk_events ADD COLUMN IF NOT EXISTS trusted_location_hash CHAR(64)"
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS login_risk_locks (
                    actor_hash CHAR(64) PRIMARY KEY,
                    locked_until TIMESTAMPTZ NOT NULL,
                    risk_level TEXT NOT NULL CHECK (risk_level IN ('HIGH', 'CRITICAL')),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )"""
            )
            conn.execute("CREATE INDEX IF NOT EXISTS login_risk_locks_expiry_idx ON login_risk_locks(locked_until)")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS auth_rate_limit_buckets (
                    bucket_hash CHAR(64) PRIMARY KEY,
                    window_started_at TIMESTAMPTZ NOT NULL,
                    attempts INTEGER NOT NULL CHECK (attempts > 0),
                    expires_at TIMESTAMPTZ NOT NULL
                )"""
            )
            conn.execute("CREATE INDEX IF NOT EXISTS auth_rate_limit_buckets_expiry_idx ON auth_rate_limit_buckets(expires_at)")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS paper_view_sessions (
                    session_hash CHAR(64) PRIMARY KEY,
                    paper_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    center_id INTEGER NOT NULL REFERENCES exam_centers(id),
                    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'ENDED', 'EXPIRED', 'FAILED')),
                    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    last_seen TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    expires_at TIMESTAMPTZ NOT NULL
                )"""
            )
            conn.execute("CREATE INDEX IF NOT EXISTS paper_view_sessions_expiry_idx ON paper_view_sessions(expires_at)")
            conn.commit()

        _schema_ready = True


_question_bank_schema_lock = threading.Lock()
_question_bank_schema_ready = False


def ensure_question_bank_schema():
    """Create the durable question bank and Bloom classification tables."""
    ensure_center_schema()
    global _question_bank_schema_ready
    if _question_bank_schema_ready:
        return

    with _question_bank_schema_lock:
        if _question_bank_schema_ready:
            return

        with connect_database() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS question_banks (
                    bank_id TEXT PRIMARY KEY,
                    owner_center_id INTEGER REFERENCES exam_centers(id) ON DELETE SET NULL,
                    filename TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    source_sha256 CHAR(64) NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PROCESSING'
                        CHECK (status IN ('PROCESSING', 'COMPLETE', 'FAILED')),
                    question_count INTEGER NOT NULL CHECK (question_count >= 0),
                    approved_count INTEGER NOT NULL DEFAULT 0 CHECK (approved_count >= 0),
                    held_count INTEGER NOT NULL DEFAULT 0 CHECK (held_count >= 0),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS question_bank_questions (
                    question_id TEXT PRIMARY KEY,
                    bank_id TEXT NOT NULL REFERENCES question_banks(bank_id) ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL CHECK (ordinal >= 1),
                    source_number INTEGER NOT NULL,
                    source_reference JSONB NOT NULL DEFAULT '{}'::jsonb,
                    question_text TEXT NOT NULL,
                    formatted JSONB NOT NULL DEFAULT '{}'::jsonb,
                    unit TEXT,
                    marks NUMERIC(8, 2) CHECK (marks IS NULL OR marks > 0),
                    topic TEXT,
                    topic_status TEXT NOT NULL DEFAULT 'UNKNOWN'
                        CHECK (topic_status IN ('HEADING', 'CLASSIFIED', 'UNKNOWN')),
                    topic_confidence DOUBLE PRECISION CHECK (topic_confidence IS NULL OR topic_confidence BETWEEN 0 AND 1),
                    classification_status TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (classification_status IN ('PENDING', 'CLASSIFYING', 'APPROVED', 'HELD')),
                    bloom_level TEXT CHECK (bloom_level IS NULL OR bloom_level IN
                        ('Remember', 'Understand', 'Apply', 'Analyze', 'Evaluate', 'Create')),
                    confidence DOUBLE PRECISION CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1),
                    confidence_scores JSONB NOT NULL DEFAULT '{}'::jsonb,
                    explanation TEXT,
                    evidence JSONB NOT NULL DEFAULT '[]'::jsonb,
                    verification_status TEXT,
                    verification_bloom_level TEXT CHECK (verification_bloom_level IS NULL OR verification_bloom_level IN
                        ('Remember', 'Understand', 'Apply', 'Analyze', 'Evaluate', 'Create')),
                    verification_confidence DOUBLE PRECISION CHECK
                        (verification_confidence IS NULL OR verification_confidence BETWEEN 0 AND 1),
                    validation_result JSONB NOT NULL DEFAULT '{}'::jsonb,
                    hold_reason TEXT,
                    classifier_model TEXT,
                    verifier_model TEXT,
                    classified_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE (bank_id, ordinal)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS question_classification_attempts (
                    attempt_id BIGSERIAL PRIMARY KEY,
                    bank_id TEXT NOT NULL REFERENCES question_banks(bank_id) ON DELETE CASCADE,
                    question_id TEXT NOT NULL REFERENCES question_bank_questions(question_id) ON DELETE CASCADE,
                    attempt_type TEXT NOT NULL CHECK
                        (attempt_type IN ('CLASSIFIER', 'VERIFIER', 'RECLASSIFIER')),
                    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
                    model_name TEXT,
                    result JSONB,
                    validation_errors JSONB NOT NULL DEFAULT '[]'::jsonb,
                    error TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS question_banks_owner_idx ON question_banks(owner_center_id)"
            )
            conn.execute(
                "ALTER TABLE question_banks ADD COLUMN IF NOT EXISTS source_security_metadata JSONB"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS question_bank_questions_bank_idx ON question_bank_questions(bank_id, ordinal)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS question_bank_questions_status_idx ON question_bank_questions(bank_id, classification_status)"
            )
            conn.execute("ALTER TABLE question_bank_questions ADD COLUMN IF NOT EXISTS topic TEXT")
            conn.execute("ALTER TABLE question_bank_questions ADD COLUMN IF NOT EXISTS topic_status TEXT NOT NULL DEFAULT 'UNKNOWN'")
            conn.execute("ALTER TABLE question_bank_questions ADD COLUMN IF NOT EXISTS topic_confidence DOUBLE PRECISION")
            conn.execute("ALTER TABLE question_bank_questions ADD COLUMN IF NOT EXISTS content_ciphertext BYTEA")
            conn.execute("ALTER TABLE question_bank_questions ADD COLUMN IF NOT EXISTS content_security_metadata JSONB")
            conn.execute("ALTER TABLE question_classification_attempts ADD COLUMN IF NOT EXISTS result_record_id TEXT")
            conn.execute("ALTER TABLE question_classification_attempts ADD COLUMN IF NOT EXISTS result_ciphertext BYTEA")
            conn.execute("ALTER TABLE question_classification_attempts ADD COLUMN IF NOT EXISTS result_security_metadata JSONB")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS generated_papers (
                    paper_id TEXT PRIMARY KEY,
                    bank_id TEXT NOT NULL REFERENCES question_banks(bank_id),
                    owner_center_id INTEGER REFERENCES exam_centers(id) ON DELETE SET NULL,
                    exam_name TEXT NOT NULL,
                    blueprint JSONB NOT NULL,
                    selected_question_ids JSONB NOT NULL,
                    status TEXT NOT NULL DEFAULT 'GENERATED',
                    security_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS generated_papers_owner_idx ON generated_papers(owner_center_id)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS question_classification_attempts_question_idx ON question_classification_attempts(question_id, attempt_id)"
            )
            conn.execute(
                """
                DO $$
                DECLARE
                    condef TEXT;
                BEGIN
                    SELECT pg_get_constraintdef(oid) INTO condef
                    FROM pg_constraint
                    WHERE conrelid = 'question_bank_questions'::regclass
                      AND conname = 'question_bank_questions_classification_status_check';
                    IF condef IS NULL OR condef NOT LIKE '%RETRY_PENDING%' OR condef NOT LIKE '%FAILED%' THEN
                        IF condef IS NOT NULL THEN
                            ALTER TABLE question_bank_questions
                                DROP CONSTRAINT question_bank_questions_classification_status_check;
                        END IF;
                        ALTER TABLE question_bank_questions
                            ADD CONSTRAINT question_bank_questions_classification_status_check
                            CHECK (classification_status IN (
                                'PENDING', 'CLASSIFYING', 'RETRY_PENDING', 'CLASSIFIED',
                                'VERIFIED', 'APPROVED', 'HELD', 'FAILED'
                            ));
                    END IF;
                END $$;
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS question_classification_jobs (
                    question_id TEXT PRIMARY KEY REFERENCES question_bank_questions(question_id) ON DELETE CASCADE,
                    bank_id TEXT NOT NULL REFERENCES question_banks(bank_id) ON DELETE CASCADE,
                    status TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (status IN ('PENDING', 'RUNNING', 'RETRY', 'QUOTA_WAIT', 'FAILED', 'COMPLETE')),
                    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
                    max_attempts INTEGER NOT NULL DEFAULT 8 CHECK (max_attempts >= 1),
                    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    lease_until TIMESTAMPTZ,
                    waiting_for_quota BOOLEAN NOT NULL DEFAULT FALSE,
                    failure_category TEXT,
                    provider TEXT NOT NULL DEFAULT 'groq',
                    model_name TEXT,
                    last_error TEXT,
                    started_at TIMESTAMPTZ,
                    completed_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            conn.execute("ALTER TABLE question_classification_jobs ADD COLUMN IF NOT EXISTS max_attempts INTEGER NOT NULL DEFAULT 8")
            conn.execute("ALTER TABLE question_classification_jobs ADD COLUMN IF NOT EXISTS waiting_for_quota BOOLEAN NOT NULL DEFAULT FALSE")
            conn.execute("ALTER TABLE question_classification_jobs ADD COLUMN IF NOT EXISTS failure_category TEXT")
            conn.execute("ALTER TABLE question_classification_jobs ADD COLUMN IF NOT EXISTS provider TEXT NOT NULL DEFAULT 'groq'")
            conn.execute("ALTER TABLE question_classification_jobs ADD COLUMN IF NOT EXISTS model_name TEXT")
            conn.execute("ALTER TABLE question_classification_jobs ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ")
            conn.execute("ALTER TABLE question_classification_jobs ADD COLUMN IF NOT EXISTS completed_at TIMESTAMPTZ")
            conn.execute(
                """
                DO $$
                DECLARE
                    condef TEXT;
                BEGIN
                    SELECT pg_get_constraintdef(oid) INTO condef
                    FROM pg_constraint
                    WHERE conrelid = 'question_classification_jobs'::regclass
                      AND conname = 'question_classification_jobs_status_check';
                    IF condef IS NULL OR condef NOT LIKE '%QUOTA_WAIT%' OR condef NOT LIKE '%FAILED%' THEN
                        IF condef IS NOT NULL THEN
                            ALTER TABLE question_classification_jobs
                                DROP CONSTRAINT question_classification_jobs_status_check;
                        END IF;
                        ALTER TABLE question_classification_jobs
                            ADD CONSTRAINT question_classification_jobs_status_check
                            CHECK (status IN ('PENDING', 'RUNNING', 'RETRY', 'QUOTA_WAIT', 'FAILED', 'COMPLETE'));
                    END IF;
                END $$;
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS question_classification_jobs_ready_idx "
                "ON question_classification_jobs(status, next_attempt_at, created_at)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS question_classification_jobs_bank_status_idx "
                "ON question_classification_jobs(bank_id, status)"
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS question_classification_worker_leases (
                    worker_key TEXT PRIMARY KEY,
                    owner_token TEXT,
                    lease_until TIMESTAMPTZ,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )"""
            )
            conn.execute(
                """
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
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS blockchain_audit_outbox_paper_idx ON blockchain_audit_outbox(paper_id, created_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS blockchain_audit_outbox_status_idx ON blockchain_audit_outbox(status, created_at ASC)"
            )
            conn.commit()

        _question_bank_schema_ready = True
