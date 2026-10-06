-- Cadastro local de contas/assuntos e regras documentais versionadas.
-- Nenhuma integração externa ou pasta é criada por esta migração.

CREATE TABLE IF NOT EXISTS document_targets (
    id TEXT PRIMARY KEY,
    target_kind TEXT NOT NULL CHECK (target_kind IN ('account','subject')),
    name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 120),
    category TEXT NOT NULL CHECK (category IN ('Contas','Notas fiscais','Outros')),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK ((target_kind='account' AND category='Contas') OR
           (target_kind='subject' AND category IN ('Notas fiscais','Outros')))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_document_targets_unique_name
    ON document_targets(target_kind,category,name COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS document_target_destinations (
    id TEXT PRIMARY KEY,
    target_id TEXT NOT NULL REFERENCES document_targets(id) ON DELETE RESTRICT,
    version INTEGER NOT NULL CHECK (version >= 1),
    folder_label TEXT NOT NULL CHECK (length(trim(folder_label)) BETWEEN 1 AND 120),
    period_layout TEXT NOT NULL DEFAULT 'YYYY/MM' CHECK (period_layout='YYYY/MM'),
    drive_connection_id TEXT,
    drive_base_folder_id TEXT,
    is_current INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0,1)),
    created_at TEXT NOT NULL,
    UNIQUE(target_id,version)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_document_target_current_destination
    ON document_target_destinations(target_id) WHERE is_current=1;

CREATE TABLE IF NOT EXISTS document_rules (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 120),
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    current_version INTEGER NOT NULL DEFAULT 0 CHECK (current_version >= 0),
    enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_rule_drafts (
    rule_id TEXT PRIMARY KEY REFERENCES document_rules(id) ON DELETE RESTRICT,
    draft_json TEXT NOT NULL,
    draft_hash TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_rule_test_runs (
    id TEXT PRIMARY KEY,
    rule_id TEXT NOT NULL REFERENCES document_rules(id) ON DELETE RESTRICT,
    rule_revision INTEGER NOT NULL,
    draft_hash TEXT NOT NULL,
    source_fingerprint TEXT NOT NULL,
    positive_passed INTEGER NOT NULL CHECK (positive_passed IN (0,1)),
    negative_passed INTEGER NOT NULL CHECK (negative_passed IN (0,1)),
    results_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_rule_versions (
    id TEXT PRIMARY KEY,
    rule_id TEXT NOT NULL REFERENCES document_rules(id) ON DELETE RESTRICT,
    version INTEGER NOT NULL CHECK (version >= 1),
    draft_hash TEXT NOT NULL,
    rule_json TEXT NOT NULL,
    test_run_id TEXT NOT NULL REFERENCES document_rule_test_runs(id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    UNIQUE(rule_id,version)
);

CREATE TRIGGER IF NOT EXISTS document_rule_versions_immutable_update
BEFORE UPDATE ON document_rule_versions
BEGIN
    SELECT RAISE(ABORT, 'document_rule_versions are immutable');
END;

CREATE TRIGGER IF NOT EXISTS document_rule_versions_immutable_delete
BEFORE DELETE ON document_rule_versions
BEGIN
    SELECT RAISE(ABORT, 'document_rule_versions are immutable');
END;

CREATE INDEX IF NOT EXISTS idx_document_rules_enabled
    ON document_rules(enabled,current_version);
CREATE INDEX IF NOT EXISTS idx_document_rule_tests_rule
    ON document_rule_test_runs(rule_id,created_at);
