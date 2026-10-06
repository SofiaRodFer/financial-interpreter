-- Schema aditivo do subsistema documental. O schema financeiro preexistente
-- não é renomeado, recriado ou versionado por esta migração.

CREATE TABLE IF NOT EXISTS document_blobs (
    id TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL UNIQUE,
    size_bytes INTEGER NOT NULL CHECK (size_bytes > 0),
    detected_mime TEXT NOT NULL,
    storage_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    blob_id TEXT NOT NULL UNIQUE REFERENCES document_blobs(id) ON DELETE RESTRICT,
    primary_original_name TEXT NOT NULL,
    current_revision INTEGER NOT NULL DEFAULT 1 CHECK (current_revision >= 1),
    ingest_state TEXT NOT NULL CHECK (ingest_state IN ('receiving','stored','failed')),
    extraction_state TEXT NOT NULL CHECK (extraction_state IN (
        'queued','running','succeeded','needs_password','failed','unsupported'
    )),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_sources (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    source_kind TEXT NOT NULL CHECK (source_kind IN (
        'local_upload','drive_legacy','drive_inbox_direct','telegram','whatsapp'
    )),
    external_key TEXT NOT NULL,
    original_name TEXT NOT NULL,
    received_at TEXT NOT NULL,
    provider_metadata_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(source_kind, external_key)
);

CREATE TABLE IF NOT EXISTS document_extractions (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    extractor_id TEXT NOT NULL,
    extractor_version TEXT NOT NULL,
    input_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'queued','running','succeeded','needs_password','failed','unsupported'
    )),
    output_json TEXT,
    started_at TEXT,
    finished_at TEXT,
    error_code TEXT,
    UNIQUE(document_id, extractor_id, extractor_version, input_sha256)
);

CREATE TABLE IF NOT EXISTS extraction_attempts (
    id TEXT PRIMARY KEY,
    extraction_id TEXT NOT NULL REFERENCES document_extractions(id) ON DELETE RESTRICT,
    attempt_no INTEGER NOT NULL CHECK (attempt_no > 0),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    outcome TEXT NOT NULL CHECK (outcome IN ('running','succeeded','needs_password','failed','unsupported')),
    error_code TEXT,
    UNIQUE(extraction_id, attempt_no)
);

CREATE TABLE IF NOT EXISTS document_revisions (
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    values_json TEXT NOT NULL,
    field_origins_json TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY(document_id, revision)
);

CREATE TABLE IF NOT EXISTS document_decisions (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    document_revision INTEGER NOT NULL,
    decision_kind TEXT NOT NULL CHECK (decision_kind IN ('suggestion','classification','organization')),
    result_json TEXT NOT NULL,
    ruleset_hash TEXT NOT NULL,
    mapping_version_id TEXT,
    extraction_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    FOREIGN KEY(document_id, document_revision)
        REFERENCES document_revisions(document_id, revision) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS document_approvals (
    id TEXT PRIMARY KEY,
    decision_id TEXT NOT NULL REFERENCES document_decisions(id) ON DELETE RESTRICT,
    approval_kind TEXT NOT NULL CHECK (approval_kind IN ('human','authorized_rule')),
    policy_version_id TEXT,
    approved_at TEXT NOT NULL,
    actor TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN (
        'ingest_remote','extract','classify','scan_drive','build_plan','execute_plan',
        'reconcile_operation','poll_inbox','link_pending_receipts','backup'
    )),
    payload_json TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN (
        'queued','running','succeeded','retry_wait','needs_attention','failed','cancelled'
    )),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    retry_cycle INTEGER NOT NULL DEFAULT 0 CHECK (retry_cycle >= 0),
    next_run_at TEXT NOT NULL,
    lease_owner TEXT,
    lease_until TEXT,
    created_at TEXT NOT NULL,
    last_error TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_ready ON jobs(status, next_run_at);

CREATE TABLE IF NOT EXISTS job_attempts (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE RESTRICT,
    retry_cycle INTEGER NOT NULL CHECK (retry_cycle >= 0),
    attempt_no INTEGER NOT NULL CHECK (attempt_no > 0),
    worker_id TEXT NOT NULL,
    claimed_at TEXT NOT NULL,
    finished_at TEXT,
    outcome TEXT NOT NULL CHECK (outcome IN (
        'running','succeeded','retry_wait','needs_attention','failed','lease_expired'
    )),
    error_code TEXT,
    UNIQUE(job_id, retry_cycle, attempt_no)
);

CREATE INDEX IF NOT EXISTS idx_document_sources_document ON document_sources(document_id);
CREATE INDEX IF NOT EXISTS idx_document_extractions_document ON document_extractions(document_id);
CREATE INDEX IF NOT EXISTS idx_document_decisions_document ON document_decisions(document_id, created_at);
CREATE INDEX IF NOT EXISTS idx_job_attempts_job ON job_attempts(job_id, retry_cycle, attempt_no);

CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    before_revision INTEGER,
    after_revision INTEGER,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_events_entity
    ON audit_events(entity_type, entity_id, created_at);
