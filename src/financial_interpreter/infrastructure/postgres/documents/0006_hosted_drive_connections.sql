-- Bind each logical destination to an owner-scoped Drive connection and root.
-- OAuth material remains in OCI Vault; PostgreSQL stores only its secret OCID.
-- Apply only to the synthetic document project until hosted parity is proven.
BEGIN;

CREATE TABLE IF NOT EXISTS docstore.google_drive_connections (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL CHECK (id ~ '^[A-Za-z0-9._:-]{1,128}$'),
    google_email TEXT NOT NULL CHECK (position('@' IN google_email) > 1),
    google_subject_id TEXT NOT NULL CHECK (length(trim(google_subject_id)) > 0),
    vault_secret_ocid TEXT NOT NULL CHECK (
        vault_secret_ocid ~ '^ocid1\.vaultsecret\.[A-Za-z0-9._-]{10,512}$'
    ),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','revoked')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, google_subject_id)
);

CREATE INDEX IF NOT EXISTS idx_docstore_drive_connections_active
    ON docstore.google_drive_connections(owner_id, id)
    WHERE status='active';

DO $constraints$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conname='document_target_destinations_drive_pair_check'
          AND conrelid='docstore.document_target_destinations'::regclass
    ) THEN
        ALTER TABLE docstore.document_target_destinations
            ADD CONSTRAINT document_target_destinations_drive_pair_check
            CHECK (
                (drive_connection_id IS NULL AND drive_base_folder_id IS NULL)
                OR
                (drive_connection_id IS NOT NULL
                 AND drive_base_folder_id IS NOT NULL
                 AND length(trim(drive_connection_id)) > 0
                 AND length(trim(drive_base_folder_id)) > 0)
            );
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conname='document_target_destinations_drive_connection_fk'
          AND conrelid='docstore.document_target_destinations'::regclass
    ) THEN
        ALTER TABLE docstore.document_target_destinations
            ADD CONSTRAINT document_target_destinations_drive_connection_fk
            FOREIGN KEY (owner_id, drive_connection_id)
            REFERENCES docstore.google_drive_connections(owner_id, id)
            ON DELETE RESTRICT;
    END IF;
END;
$constraints$;

CREATE INDEX IF NOT EXISTS idx_docstore_target_destination_drive_connection
    ON docstore.document_target_destinations(owner_id, drive_connection_id)
    WHERE is_current AND drive_connection_id IS NOT NULL;

ALTER TABLE docstore.google_drive_connections ENABLE ROW LEVEL SECURITY;
ALTER TABLE docstore.google_drive_connections FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_scope ON docstore.google_drive_connections
    USING (owner_id = docstore.current_owner_id())
    WITH CHECK (owner_id = docstore.current_owner_id());

-- The application can resolve a configured connection but cannot create,
-- replace, or revoke its Vault reference through its normal owner role.
GRANT SELECT ON TABLE docstore.google_drive_connections TO fi_app;

COMMIT;
