-- Vínculos explícitos e reversíveis entre uma fatura e seus comprovantes.
-- Nenhuma relação é inferida por valor, data, pasta ou nome de arquivo.

CREATE TABLE IF NOT EXISTS document_groups (
    id TEXT PRIMARY KEY,
    group_kind TEXT NOT NULL CHECK (group_kind IN ('bill_payment')),
    account_id TEXT REFERENCES document_targets(id) ON DELETE RESTRICT,
    competence TEXT,
    external_reference TEXT,
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','closed')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_group_members (
    id TEXT PRIMARY KEY,
    group_id TEXT NOT NULL REFERENCES document_groups(id) ON DELETE RESTRICT,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    role TEXT NOT NULL CHECK (role IN ('bill','payment_receipt')),
    link_kind TEXT NOT NULL CHECK (link_kind='confirmed'),
    evidence_json TEXT NOT NULL DEFAULT '{}',
    added_at TEXT NOT NULL,
    removed_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_document_group_active_document
    ON document_group_members(document_id) WHERE removed_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_document_group_active_bill
    ON document_group_members(group_id) WHERE role='bill' AND removed_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_document_group_members_active
    ON document_group_members(group_id, removed_at, role);
