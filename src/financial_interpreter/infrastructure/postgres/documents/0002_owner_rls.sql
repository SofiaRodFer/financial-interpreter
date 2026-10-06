-- Backend transactions must set this from the authenticated API identity
-- with SET LOCAL app.owner_id = '<uuid>' before accessing tenant data.
BEGIN;

CREATE OR REPLACE FUNCTION docstore.current_owner_id()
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
        WHERE schemaname = 'docstore'
          AND tablename <> 'schema_migrations'
    LOOP
        EXECUTE format('ALTER TABLE docstore.%I ENABLE ROW LEVEL SECURITY', table_name);
        EXECUTE format('ALTER TABLE docstore.%I FORCE ROW LEVEL SECURITY', table_name);
        EXECUTE format(
            'CREATE POLICY owner_scope ON docstore.%I '
            'USING (owner_id = docstore.current_owner_id()) '
            'WITH CHECK (owner_id = docstore.current_owner_id())',
            table_name
        );
    END LOOP;
END;
$migration$;

COMMIT;
