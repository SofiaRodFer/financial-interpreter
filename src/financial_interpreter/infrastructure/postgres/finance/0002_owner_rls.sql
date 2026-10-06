-- Backend transactions must set this from the authenticated API identity
-- with SET LOCAL app.owner_id = '<uuid>' before accessing tenant data.
BEGIN;

CREATE OR REPLACE FUNCTION finance.current_owner_id()
RETURNS UUID
LANGUAGE SQL
STABLE
PARALLEL SAFE
AS $owner$
    SELECT NULLIF(current_setting('app.owner_id', true), '')::UUID
$owner$;

DO $migration$
DECLARE
    table_name TEXT;
BEGIN
    FOR table_name IN
        SELECT tablename
        FROM pg_catalog.pg_tables
        WHERE schemaname = 'finance'
          AND tablename <> 'schema_migrations'
    LOOP
        EXECUTE format('ALTER TABLE finance.%I ENABLE ROW LEVEL SECURITY', table_name);
        EXECUTE format('ALTER TABLE finance.%I FORCE ROW LEVEL SECURITY', table_name);
        EXECUTE format(
            'CREATE POLICY owner_scope ON finance.%I '
            'USING (owner_id = finance.current_owner_id()) '
            'WITH CHECK (owner_id = finance.current_owner_id())',
            table_name
        );
    END LOOP;
END;
$migration$;

COMMIT;
