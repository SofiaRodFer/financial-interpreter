-- Conexão de prova somente leitura e uma raiz explicitamente selecionada.
-- OAuth token permanece no Keychain; este schema guarda apenas sua referência.

CREATE TABLE IF NOT EXISTS google_connections (
    id TEXT PRIMARY KEY,
    google_subject_id TEXT NOT NULL,
    display_email TEXT NOT NULL,
    capability_mode TEXT NOT NULL CHECK (capability_mode='read_only_test'),
    token_key_ref TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('connected','disconnected','reauth_required')),
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS drive_roots (
    id TEXT PRIMARY KEY,
    connection_id TEXT NOT NULL REFERENCES google_connections(id) ON DELETE RESTRICT,
    folder_id TEXT NOT NULL,
    root_kind TEXT NOT NULL CHECK (root_kind='test_archive'),
    display_name TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(connection_id,root_kind)
);

CREATE INDEX IF NOT EXISTS idx_drive_roots_active
    ON drive_roots(connection_id,root_kind,active);
