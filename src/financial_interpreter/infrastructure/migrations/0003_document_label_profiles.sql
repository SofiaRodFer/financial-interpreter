-- Perfis locais e versionados de extração por rótulo literal.

CREATE TABLE IF NOT EXISTS document_label_profiles (
    target_id TEXT PRIMARY KEY REFERENCES document_targets(id) ON DELETE RESTRICT,
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    current_version INTEGER NOT NULL DEFAULT 0 CHECK (current_version >= 0),
    enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0,1)),
    draft_json TEXT NOT NULL,
    draft_hash TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_label_profile_test_runs (
    id TEXT PRIMARY KEY,
    target_id TEXT NOT NULL REFERENCES document_targets(id) ON DELETE RESTRICT,
    profile_revision INTEGER NOT NULL,
    draft_hash TEXT NOT NULL,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    source_fingerprint TEXT NOT NULL,
    passed INTEGER NOT NULL CHECK (passed IN (0,1)),
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_label_profile_versions (
    id TEXT PRIMARY KEY,
    target_id TEXT NOT NULL REFERENCES document_targets(id) ON DELETE RESTRICT,
    version INTEGER NOT NULL CHECK (version >= 1),
    profile_hash TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    test_run_id TEXT NOT NULL REFERENCES document_label_profile_test_runs(id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    UNIQUE(target_id,version)
);

CREATE TRIGGER IF NOT EXISTS document_label_profile_versions_immutable_update
BEFORE UPDATE ON document_label_profile_versions
BEGIN
    SELECT RAISE(ABORT, 'document_label_profile_versions are immutable');
END;

CREATE TRIGGER IF NOT EXISTS document_label_profile_versions_immutable_delete
BEFORE DELETE ON document_label_profile_versions
BEGIN
    SELECT RAISE(ABORT, 'document_label_profile_versions are immutable');
END;

CREATE INDEX IF NOT EXISTS idx_document_label_profile_test_target
    ON document_label_profile_test_runs(target_id,created_at);
