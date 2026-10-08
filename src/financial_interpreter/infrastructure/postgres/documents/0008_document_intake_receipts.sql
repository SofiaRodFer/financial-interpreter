-- Durable owner-scoped receipts for uploads staged outside PostgreSQL.
-- The job row is the transactional outbox once staging has been verified.
BEGIN;

CREATE TABLE IF NOT EXISTS docstore.document_intake_receipts (
    owner_id UUID NOT NULL,
    id UUID NOT NULL,
    source_kind TEXT NOT NULL CHECK (
        source_kind IN ('local_upload','telegram','whatsapp')
    ),
    idempotency_key TEXT NOT NULL CHECK (
        length(trim(idempotency_key)) BETWEEN 1 AND 240
        AND idempotency_key !~ '[[:cntrl:]]'
    ),
    original_name TEXT NOT NULL CHECK (
        length(trim(original_name)) BETWEEN 1 AND 255
        AND original_name !~ '[[:cntrl:]]'
        AND position('/' IN original_name) = 0
        AND position(chr(92) IN original_name) = 0
    ),
    status TEXT NOT NULL CHECK (
        status IN ('receiving','queued','completed','needs_attention')
    ),
    storage_key TEXT,
    CONSTRAINT document_intake_receipts_storage_key_check CHECK (
        storage_key IS NULL OR (
            length(storage_key) BETWEEN 11 AND 1034
            AND storage_key ~ '^oci-stage:[A-Za-z0-9._/-]+$'
            AND storage_key !~ '(^|/)[.][.]?(/|$)'
            AND right(storage_key, length(id::text) + 5) = '/' || id::text || '.bin'
        )
    ),
    sha256 CHAR(64) CHECK (sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'),
    size_bytes BIGINT CHECK (size_bytes IS NULL OR size_bytes > 0),
    detected_mime TEXT CHECK (
        detected_mime IS NULL OR detected_mime IN (
            'application/pdf','application/xml','image/jpeg','image/png'
        )
    ),
    document_id TEXT,
    job_id TEXT,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, source_kind, idempotency_key),
    UNIQUE (owner_id, storage_key),
    UNIQUE (owner_id, job_id),
    FOREIGN KEY (owner_id, document_id)
        REFERENCES docstore.documents(owner_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (owner_id, job_id)
        REFERENCES docstore.jobs(owner_id, id) ON DELETE RESTRICT,
    CHECK (
        (storage_key IS NULL AND sha256 IS NULL AND size_bytes IS NULL
         AND detected_mime IS NULL)
        OR
        (storage_key IS NOT NULL AND sha256 IS NOT NULL AND size_bytes IS NOT NULL
         AND detected_mime IS NOT NULL)
    ),
    CHECK (
        (status = 'receiving' AND storage_key IS NULL AND job_id IS NULL
         AND document_id IS NULL)
        OR
        (status = 'queued' AND storage_key IS NOT NULL AND job_id IS NOT NULL
         AND document_id IS NULL)
        OR
        (status = 'completed' AND storage_key IS NOT NULL AND job_id IS NOT NULL
         AND document_id IS NOT NULL)
        OR
        (status = 'needs_attention' AND storage_key IS NOT NULL AND job_id IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_docstore_intake_receipts_pending
    ON docstore.document_intake_receipts(owner_id, status, updated_at)
    WHERE status IN ('receiving','queued','needs_attention');

ALTER TABLE docstore.document_intake_receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE docstore.document_intake_receipts FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_scope ON docstore.document_intake_receipts
    USING (owner_id = docstore.current_owner_id())
    WITH CHECK (owner_id = docstore.current_owner_id());

-- RLS scopes receipt creation, updates and cleanup to the authenticated owner.
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE docstore.document_intake_receipts TO fi_app;

COMMENT ON TABLE docstore.document_intake_receipts IS
    'Owner-scoped durable upload receipt; verified staging and ingest_remote job are committed together.';

COMMIT;
