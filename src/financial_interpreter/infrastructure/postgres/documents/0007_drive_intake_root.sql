-- Configure one owner-scoped Drive folder for new document intake.
-- OAuth credentials remain in OCI Vault; this stores only the Drive folder ID.
BEGIN;

ALTER TABLE docstore.google_drive_connections
    ADD COLUMN IF NOT EXISTS intake_root_folder_id TEXT;

DO $constraints$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conname='google_drive_connections_intake_root_folder_id_check'
          AND conrelid='docstore.google_drive_connections'::regclass
    ) THEN
        ALTER TABLE docstore.google_drive_connections
            ADD CONSTRAINT google_drive_connections_intake_root_folder_id_check
            CHECK (
                intake_root_folder_id IS NULL
                OR intake_root_folder_id ~ '^[A-Za-z0-9_-]{1,256}$'
            );
    END IF;
END;
$constraints$;

COMMENT ON COLUMN docstore.google_drive_connections.intake_root_folder_id IS
    'Owner-configured Google Drive folder for new document originals; credentials remain in OCI Vault.';

COMMIT;
