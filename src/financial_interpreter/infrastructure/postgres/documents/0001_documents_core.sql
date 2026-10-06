-- Initial PostgreSQL shape for the isolated document domain.
-- Apply only to the synthetic document project until adapter parity is proven.
-- Every row is scoped by the UUID resolved by the authenticated application API.

BEGIN;

CREATE SCHEMA IF NOT EXISTS docstore;

CREATE TABLE IF NOT EXISTS docstore.schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    sha256 CHAR(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS docstore.document_blobs (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size_bytes BIGINT NOT NULL CHECK (size_bytes > 0),
    detected_mime TEXT NOT NULL,
    storage_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, sha256),
    UNIQUE (owner_id, storage_key)
);

CREATE TABLE IF NOT EXISTS docstore.documents (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    blob_id TEXT NOT NULL,
    primary_original_name TEXT NOT NULL,
    current_revision INTEGER NOT NULL DEFAULT 1 CHECK (current_revision >= 1),
    ingest_state TEXT NOT NULL CHECK (ingest_state IN ('receiving','stored','failed')),
    extraction_state TEXT NOT NULL CHECK (extraction_state IN (
        'queued','running','succeeded','needs_password','failed','unsupported'
    )),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, blob_id),
    FOREIGN KEY (owner_id, blob_id)
        REFERENCES docstore.document_blobs(owner_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS docstore.document_sources (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    source_kind TEXT NOT NULL CHECK (source_kind IN (
        'local_upload','drive_legacy','drive_inbox_direct','telegram','whatsapp'
    )),
    external_key TEXT NOT NULL,
    original_name TEXT NOT NULL,
    received_at TEXT NOT NULL,
    provider_metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, source_kind, external_key),
    FOREIGN KEY (owner_id, document_id)
        REFERENCES docstore.documents(owner_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS docstore.document_extractions (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    extractor_id TEXT NOT NULL,
    extractor_version TEXT NOT NULL,
    input_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'queued','running','succeeded','needs_password','failed','unsupported'
    )),
    output_json JSONB,
    started_at TEXT,
    finished_at TEXT,
    error_code TEXT,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, document_id, extractor_id, extractor_version, input_sha256),
    FOREIGN KEY (owner_id, document_id)
        REFERENCES docstore.documents(owner_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS docstore.extraction_attempts (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    extraction_id TEXT NOT NULL,
    attempt_no INTEGER NOT NULL CHECK (attempt_no > 0),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    outcome TEXT NOT NULL CHECK (outcome IN (
        'running','succeeded','needs_password','failed','unsupported'
    )),
    error_code TEXT,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, extraction_id, attempt_no),
    FOREIGN KEY (owner_id, extraction_id)
        REFERENCES docstore.document_extractions(owner_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS docstore.document_revisions (
    owner_id UUID NOT NULL,
    document_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    values_json JSONB NOT NULL,
    field_origins_json JSONB NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, document_id, revision),
    FOREIGN KEY (owner_id, document_id)
        REFERENCES docstore.documents(owner_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS docstore.document_decisions (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    document_revision INTEGER NOT NULL,
    decision_kind TEXT NOT NULL CHECK (decision_kind IN (
        'suggestion','classification','organization'
    )),
    result_json JSONB NOT NULL,
    ruleset_hash TEXT NOT NULL,
    mapping_version_id TEXT,
    extraction_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, id),
    FOREIGN KEY (owner_id, document_id, document_revision)
        REFERENCES docstore.document_revisions(owner_id, document_id, revision)
        ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS docstore.document_approvals (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    decision_id TEXT NOT NULL,
    approval_kind TEXT NOT NULL CHECK (approval_kind IN ('human','authorized_rule')),
    policy_version_id TEXT,
    approved_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    PRIMARY KEY (owner_id, id),
    FOREIGN KEY (owner_id, decision_id)
        REFERENCES docstore.document_decisions(owner_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS docstore.jobs (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN (
        'ingest_remote','extract','classify','scan_drive','build_plan','execute_plan',
        'reconcile_operation','poll_inbox','link_pending_receipts','backup'
    )),
    payload_json JSONB NOT NULL,
    idempotency_key TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'queued','running','succeeded','retry_wait','needs_attention','failed','cancelled'
    )),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    retry_cycle INTEGER NOT NULL DEFAULT 0 CHECK (retry_cycle >= 0),
    next_run_at TEXT NOT NULL,
    lease_owner TEXT,
    lease_until TEXT,
    created_at TEXT NOT NULL,
    last_error TEXT,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_docstore_jobs_ready
    ON docstore.jobs(owner_id, status, next_run_at);

CREATE TABLE IF NOT EXISTS docstore.job_attempts (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    job_id TEXT NOT NULL,
    retry_cycle INTEGER NOT NULL CHECK (retry_cycle >= 0),
    attempt_no INTEGER NOT NULL CHECK (attempt_no > 0),
    worker_id TEXT NOT NULL,
    claimed_at TEXT NOT NULL,
    finished_at TEXT,
    outcome TEXT NOT NULL CHECK (outcome IN (
        'running','succeeded','retry_wait','needs_attention','failed','lease_expired'
    )),
    error_code TEXT,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, job_id, retry_cycle, attempt_no),
    FOREIGN KEY (owner_id, job_id)
        REFERENCES docstore.jobs(owner_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS docstore.audit_events (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    before_revision INTEGER,
    after_revision INTEGER,
    metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    PRIMARY KEY (owner_id, id)
);

CREATE INDEX IF NOT EXISTS idx_docstore_audit_entity
    ON docstore.audit_events(owner_id, entity_type, entity_id, created_at);
CREATE INDEX IF NOT EXISTS idx_docstore_document_sources_document
    ON docstore.document_sources(owner_id, document_id);
CREATE INDEX IF NOT EXISTS idx_docstore_document_extractions_document
    ON docstore.document_extractions(owner_id, document_id);
CREATE INDEX IF NOT EXISTS idx_docstore_document_decisions_document
    ON docstore.document_decisions(owner_id, document_id, created_at);
CREATE INDEX IF NOT EXISTS idx_docstore_job_attempts_job
    ON docstore.job_attempts(owner_id, job_id, retry_cycle, attempt_no);

CREATE TABLE IF NOT EXISTS docstore.document_targets (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    target_kind TEXT NOT NULL CHECK (target_kind IN ('account','subject')),
    name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 120),
    category TEXT NOT NULL CHECK (category IN ('Contas','Notas fiscais','Outros')),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, id),
    CHECK ((target_kind='account' AND category='Contas') OR
           (target_kind='subject' AND category IN ('Notas fiscais','Outros')))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_docstore_targets_unique_name
    ON docstore.document_targets(owner_id, target_kind, category, lower(name));

CREATE TABLE IF NOT EXISTS docstore.document_target_destinations (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    folder_label TEXT NOT NULL CHECK (length(trim(folder_label)) BETWEEN 1 AND 120),
    period_layout TEXT NOT NULL DEFAULT 'YYYY/MM' CHECK (period_layout='YYYY/MM'),
    drive_connection_id TEXT,
    drive_base_folder_id TEXT,
    is_current BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, target_id, version),
    FOREIGN KEY (owner_id, target_id)
        REFERENCES docstore.document_targets(owner_id, id) ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_docstore_target_current_destination
    ON docstore.document_target_destinations(owner_id, target_id) WHERE is_current;

CREATE TABLE IF NOT EXISTS docstore.document_rules (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 120),
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    current_version INTEGER NOT NULL DEFAULT 0 CHECK (current_version >= 0),
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, id)
);

CREATE TABLE IF NOT EXISTS docstore.document_rule_drafts (
    owner_id UUID NOT NULL,
    rule_id TEXT NOT NULL,
    draft_json JSONB NOT NULL,
    draft_hash TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, rule_id),
    FOREIGN KEY (owner_id, rule_id)
        REFERENCES docstore.document_rules(owner_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS docstore.document_rule_test_runs (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    rule_revision INTEGER NOT NULL,
    draft_hash TEXT NOT NULL,
    source_fingerprint TEXT NOT NULL,
    positive_passed BOOLEAN NOT NULL,
    negative_passed BOOLEAN NOT NULL,
    results_json JSONB NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, id),
    FOREIGN KEY (owner_id, rule_id)
        REFERENCES docstore.document_rules(owner_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS docstore.document_rule_versions (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    draft_hash TEXT NOT NULL,
    rule_json JSONB NOT NULL,
    test_run_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, rule_id, version),
    FOREIGN KEY (owner_id, rule_id)
        REFERENCES docstore.document_rules(owner_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (owner_id, test_run_id)
        REFERENCES docstore.document_rule_test_runs(owner_id, id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_docstore_rules_enabled
    ON docstore.document_rules(owner_id, enabled, current_version);
CREATE INDEX IF NOT EXISTS idx_docstore_rule_tests_rule
    ON docstore.document_rule_test_runs(owner_id, rule_id, created_at);

CREATE TABLE IF NOT EXISTS docstore.document_label_profiles (
    owner_id UUID NOT NULL,
    target_id TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    current_version INTEGER NOT NULL DEFAULT 0 CHECK (current_version >= 0),
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    draft_json JSONB NOT NULL,
    draft_hash TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, target_id),
    FOREIGN KEY (owner_id, target_id)
        REFERENCES docstore.document_targets(owner_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS docstore.document_label_profile_test_runs (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    profile_revision INTEGER NOT NULL,
    draft_hash TEXT NOT NULL,
    document_id TEXT NOT NULL,
    source_fingerprint TEXT NOT NULL,
    passed BOOLEAN NOT NULL,
    result_json JSONB NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, id),
    FOREIGN KEY (owner_id, target_id)
        REFERENCES docstore.document_targets(owner_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (owner_id, document_id)
        REFERENCES docstore.documents(owner_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS docstore.document_label_profile_versions (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    profile_hash TEXT NOT NULL,
    profile_json JSONB NOT NULL,
    test_run_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, target_id, version),
    FOREIGN KEY (owner_id, target_id)
        REFERENCES docstore.document_targets(owner_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (owner_id, test_run_id)
        REFERENCES docstore.document_label_profile_test_runs(owner_id, id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_docstore_label_profile_test_target
    ON docstore.document_label_profile_test_runs(owner_id, target_id, created_at);

CREATE TABLE IF NOT EXISTS docstore.document_groups (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    group_kind TEXT NOT NULL CHECK (group_kind IN ('bill_payment')),
    account_id TEXT,
    competence TEXT,
    external_reference TEXT,
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','closed')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, id),
    FOREIGN KEY (owner_id, account_id)
        REFERENCES docstore.document_targets(owner_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS docstore.document_group_members (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    group_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('bill','payment_receipt')),
    link_kind TEXT NOT NULL CHECK (link_kind='confirmed'),
    evidence_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    added_at TEXT NOT NULL,
    removed_at TEXT,
    PRIMARY KEY (owner_id, id),
    FOREIGN KEY (owner_id, group_id)
        REFERENCES docstore.document_groups(owner_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (owner_id, document_id)
        REFERENCES docstore.documents(owner_id, id) ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_docstore_group_active_document
    ON docstore.document_group_members(owner_id, document_id) WHERE removed_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_docstore_group_active_bill
    ON docstore.document_group_members(owner_id, group_id)
    WHERE role='bill' AND removed_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_docstore_group_members_active
    ON docstore.document_group_members(owner_id, group_id, removed_at, role);

CREATE OR REPLACE FUNCTION docstore.reject_immutable_version_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'version rows are immutable';
END;
$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'document_rule_versions_immutable_update'
          AND tgrelid = 'docstore.document_rule_versions'::regclass
    ) THEN
        CREATE TRIGGER document_rule_versions_immutable_update
        BEFORE UPDATE OR DELETE ON docstore.document_rule_versions
        FOR EACH ROW EXECUTE FUNCTION docstore.reject_immutable_version_mutation();
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'document_label_profile_versions_immutable_update'
          AND tgrelid = 'docstore.document_label_profile_versions'::regclass
    ) THEN
        CREATE TRIGGER document_label_profile_versions_immutable_update
        BEFORE UPDATE OR DELETE ON docstore.document_label_profile_versions
        FOR EACH ROW EXECUTE FUNCTION docstore.reject_immutable_version_mutation();
    END IF;
END;
$$;

COMMIT;
