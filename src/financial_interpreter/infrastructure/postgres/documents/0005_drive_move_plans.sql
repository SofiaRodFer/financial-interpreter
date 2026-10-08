-- Persist the exact preview snapshot before a user can approve any file move.
-- Apply only to the synthetic document project until hosted parity is proven.
BEGIN;

CREATE TABLE IF NOT EXISTS docstore.drive_move_plans (
    owner_id UUID NOT NULL,
    plan_id TEXT NOT NULL,
    plan_item_id TEXT NOT NULL,
    plan_hash CHAR(64) NOT NULL CHECK (plan_hash ~ '^[0-9a-f]{64}$'),
    document_id TEXT NOT NULL,
    document_revision INTEGER NOT NULL CHECK (document_revision > 0),
    created_by UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    snapshot_json JSONB NOT NULL CHECK (jsonb_typeof(snapshot_json) = 'object'),
    PRIMARY KEY (owner_id, plan_id, plan_item_id),
    FOREIGN KEY (owner_id, document_id, document_revision)
        REFERENCES docstore.document_revisions(owner_id, document_id, revision)
        ON DELETE RESTRICT,
    CHECK (created_by = owner_id),
    CHECK (expires_at > created_at),
    CHECK (expires_at <= created_at + INTERVAL '24 hours')
);

CREATE INDEX IF NOT EXISTS idx_docstore_drive_move_plans_document
    ON docstore.drive_move_plans(owner_id, document_id, document_revision);

CREATE TRIGGER drive_move_plans_immutable
BEFORE UPDATE OR DELETE ON docstore.drive_move_plans
FOR EACH ROW EXECUTE FUNCTION docstore.reject_immutable_version_mutation();

ALTER TABLE docstore.drive_move_plans ENABLE ROW LEVEL SECURITY;
ALTER TABLE docstore.drive_move_plans FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_scope ON docstore.drive_move_plans
    USING (owner_id = docstore.current_owner_id())
    WITH CHECK (owner_id = docstore.current_owner_id());

GRANT SELECT, INSERT ON TABLE docstore.drive_move_plans TO fi_app;

COMMIT;
