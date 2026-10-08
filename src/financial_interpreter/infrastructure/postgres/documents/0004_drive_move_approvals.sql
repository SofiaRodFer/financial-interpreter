-- Immutable, owner-scoped approval snapshots and atomic Drive move jobs.
-- Apply only to the synthetic document project until hosted parity is proven.
BEGIN;

CREATE TABLE IF NOT EXISTS docstore.drive_move_approvals (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    plan_item_id TEXT NOT NULL,
    plan_hash CHAR(64) NOT NULL CHECK (plan_hash ~ '^[0-9a-f]{64}$'),
    document_id TEXT NOT NULL,
    document_revision INTEGER NOT NULL CHECK (document_revision > 0),
    approved_by UUID NOT NULL,
    approved_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    snapshot_json JSONB NOT NULL CHECK (jsonb_typeof(snapshot_json) = 'object'),
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, plan_id, plan_item_id),
    FOREIGN KEY (owner_id, document_id, document_revision)
        REFERENCES docstore.document_revisions(owner_id, document_id, revision)
        ON DELETE RESTRICT,
    CHECK (expires_at > approved_at),
    CHECK (expires_at <= approved_at + INTERVAL '24 hours')
);

CREATE INDEX IF NOT EXISTS idx_docstore_drive_move_approvals_document
    ON docstore.drive_move_approvals(owner_id, document_id, document_revision);

CREATE TRIGGER drive_move_approvals_immutable
BEFORE UPDATE OR DELETE ON docstore.drive_move_approvals
FOR EACH ROW EXECUTE FUNCTION docstore.reject_immutable_version_mutation();

CREATE TABLE IF NOT EXISTS docstore.drive_move_operations (
    owner_id UUID NOT NULL,
    approval_id TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (owner_id, approval_id),
    FOREIGN KEY (owner_id, approval_id)
        REFERENCES docstore.drive_move_approvals(owner_id, id) ON DELETE RESTRICT
);

CREATE TRIGGER drive_move_operations_immutable
BEFORE UPDATE OR DELETE ON docstore.drive_move_operations
FOR EACH ROW EXECUTE FUNCTION docstore.reject_immutable_version_mutation();

ALTER TABLE docstore.drive_move_approvals ENABLE ROW LEVEL SECURITY;
ALTER TABLE docstore.drive_move_approvals FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_scope ON docstore.drive_move_approvals
    USING (owner_id = docstore.current_owner_id())
    WITH CHECK (owner_id = docstore.current_owner_id());
ALTER TABLE docstore.drive_move_operations ENABLE ROW LEVEL SECURITY;
ALTER TABLE docstore.drive_move_operations FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_scope ON docstore.drive_move_operations
    USING (owner_id = docstore.current_owner_id())
    WITH CHECK (owner_id = docstore.current_owner_id());

-- The runtime can create and verify an approval snapshot but cannot rewrite or
-- erase it after a job has been accepted.
GRANT SELECT, INSERT ON TABLE docstore.drive_move_approvals TO fi_app;
GRANT SELECT, INSERT ON TABLE docstore.drive_move_operations TO fi_app;

COMMIT;
