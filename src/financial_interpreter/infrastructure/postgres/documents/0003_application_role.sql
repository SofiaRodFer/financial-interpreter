-- Restricted role for the document API. It has no login or bypass privilege;
-- a later credentialed login role may be granted membership after vault setup.
BEGIN;

DO $role$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'fi_app') THEN
        CREATE ROLE fi_app
            NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
END;
$role$;

GRANT USAGE ON SCHEMA docstore TO fi_app;
GRANT EXECUTE ON FUNCTION docstore.current_owner_id() TO fi_app;

DO $grants$
DECLARE
    table_name TEXT;
BEGIN
    FOR table_name IN
        SELECT tablename
        FROM pg_catalog.pg_tables
        WHERE schemaname = 'docstore'
          AND tablename <> 'schema_migrations'
    LOOP
        EXECUTE format(
            'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE docstore.%I TO fi_app',
            table_name
        );
    END LOOP;
END;
$grants$;

COMMIT;
