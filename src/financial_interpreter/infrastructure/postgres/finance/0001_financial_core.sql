-- Initial PostgreSQL shape for the existing finance domain.
-- Apply only to the synthetic finance project until migration and parity tests pass.
-- Values from SQLite remain exact: monetary columns use NUMERIC, raw payloads JSONB.

BEGIN;

CREATE SCHEMA IF NOT EXISTS finance;

CREATE TABLE IF NOT EXISTS finance.schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    sha256 CHAR(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS finance.transactions (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    source TEXT NOT NULL,
    account_id TEXT NOT NULL,
    occurred_on DATE NOT NULL,
    description TEXT NOT NULL,
    amount NUMERIC(24, 2) NOT NULL,
    currency TEXT NOT NULL,
    original_amount NUMERIC(24, 2),
    original_currency TEXT,
    external_id TEXT,
    source_key TEXT NOT NULL,
    source_category TEXT,
    category TEXT,
    expense_category TEXT,
    transaction_category TEXT,
    transaction_subcategory TEXT,
    classification_origin TEXT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    excluded BOOLEAN NOT NULL DEFAULT FALSE,
    parent_id TEXT,
    superseded_by TEXT,
    raw_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    occurred_at TEXT,
    source_created_at TEXT,
    source_updated_at TEXT,
    source_category_id TEXT,
    provider_code TEXT,
    provider_id TEXT,
    operation_type TEXT,
    operation_type_additional_info TEXT,
    payment_method TEXT,
    payer_name TEXT,
    receiver_name TEXT,
    merchant_name TEXT,
    merchant_business_name TEXT,
    merchant_cnpj TEXT,
    merchant_category TEXT,
    installment_number INTEGER,
    total_installments INTEGER,
    total_amount NUMERIC(24, 2),
    purchase_date TEXT,
    exported_at TEXT,
    export_hash TEXT,
    source_deleted_at TEXT,
    source_deletion_event_id TEXT,
    created_at TEXT NOT NULL DEFAULT (to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')),
    updated_at TEXT NOT NULL DEFAULT (to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')),
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, source_key),
    FOREIGN KEY (owner_id, parent_id)
        REFERENCES finance.transactions(owner_id, id)
        DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_id, superseded_by)
        REFERENCES finance.transactions(owner_id, id)
        DEFERRABLE INITIALLY DEFERRED
);

CREATE INDEX IF NOT EXISTS idx_finance_transactions_date
    ON finance.transactions(owner_id, occurred_on DESC, id);
CREATE INDEX IF NOT EXISTS idx_finance_transactions_external
    ON finance.transactions(owner_id, source, external_id);
CREATE INDEX IF NOT EXISTS idx_finance_transactions_parent
    ON finance.transactions(owner_id, parent_id) WHERE parent_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_finance_transactions_source_deleted
    ON finance.transactions(owner_id, source_deleted_at)
    WHERE source_deleted_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS finance.investment_snapshots (
    owner_id UUID NOT NULL,
    investment_id TEXT NOT NULL,
    captured_on DATE NOT NULL,
    item_id TEXT NOT NULL,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    subtype TEXT,
    institution TEXT,
    balance NUMERIC(24, 2) NOT NULL,
    currency TEXT NOT NULL,
    amount_original NUMERIC(24, 2),
    amount_profit NUMERIC(24, 2),
    amount_withdrawal NUMERIC(24, 2),
    due_date TEXT,
    grace_period_date TEXT,
    issuer TEXT,
    rate TEXT,
    rate_type TEXT,
    fixed_annual_rate TEXT,
    investment_status TEXT,
    annual_rate TEXT,
    last_month_rate TEXT,
    last_twelve_months_rate TEXT,
    updated_at TEXT,
    raw_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TEXT NOT NULL DEFAULT (to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')),
    PRIMARY KEY (owner_id, investment_id, captured_on)
);
CREATE INDEX IF NOT EXISTS idx_finance_investment_snapshots_date
    ON finance.investment_snapshots(owner_id, captured_on);

CREATE TABLE IF NOT EXISTS finance.classification_rules (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    name TEXT NOT NULL,
    match_type TEXT NOT NULL,
    pattern TEXT NOT NULL,
    expense_category TEXT NOT NULL,
    transaction_category TEXT NOT NULL,
    transaction_subcategory TEXT NOT NULL,
    conditions_json JSONB,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TEXT NOT NULL DEFAULT (to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')),
    PRIMARY KEY (owner_id, id)
);
CREATE INDEX IF NOT EXISTS idx_finance_classification_rules_enabled
    ON finance.classification_rules(owner_id, enabled, created_at);

CREATE TABLE IF NOT EXISTS finance.exclusion_rules (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    name TEXT NOT NULL,
    match_type TEXT NOT NULL,
    pattern TEXT NOT NULL,
    conditions_json JSONB,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TEXT NOT NULL DEFAULT (to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')),
    PRIMARY KEY (owner_id, id)
);

CREATE TABLE IF NOT EXISTS finance.manual_templates (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    name TEXT NOT NULL,
    occurred_on DATE NOT NULL,
    description TEXT NOT NULL,
    direction TEXT NOT NULL,
    account_id TEXT NOT NULL,
    category TEXT,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TEXT NOT NULL DEFAULT (to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')),
    updated_at TEXT NOT NULL DEFAULT (to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')),
    PRIMARY KEY (owner_id, id)
);

CREATE TABLE IF NOT EXISTS finance.accounts (
    owner_id UUID NOT NULL,
    account_id TEXT NOT NULL,
    source TEXT NOT NULL,
    item_id TEXT,
    institution TEXT,
    type TEXT,
    subtype TEXT,
    number TEXT,
    api_name TEXT,
    marketing_name TEXT,
    currency TEXT,
    alias TEXT,
    raw_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TEXT NOT NULL DEFAULT (to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')),
    updated_at TEXT NOT NULL DEFAULT (to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')),
    PRIMARY KEY (owner_id, account_id)
);

-- Secret values live in the hosting secret manager; secret rows are presence markers only.
CREATE TABLE IF NOT EXISTS finance.app_settings (
    owner_id UUID NOT NULL,
    key TEXT NOT NULL,
    value TEXT,
    is_secret BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TEXT NOT NULL DEFAULT (to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')),
    PRIMARY KEY (owner_id, key),
    CHECK (NOT is_secret OR value IS NULL)
);

CREATE TABLE IF NOT EXISTS finance.historical_entries (
    owner_id UUID NOT NULL,
    fingerprint TEXT NOT NULL,
    source_document_id TEXT NOT NULL,
    source_sheet_id TEXT NOT NULL,
    source_sheet_name TEXT NOT NULL,
    source_cell TEXT NOT NULL,
    period TEXT NOT NULL,
    date_precision TEXT NOT NULL,
    expense_category TEXT NOT NULL,
    transaction_category TEXT NOT NULL,
    transaction_subcategory TEXT NOT NULL,
    component_index INTEGER NOT NULL,
    amount NUMERIC(24, 2) NOT NULL,
    formula TEXT,
    effective_cell_value TEXT NOT NULL,
    parse_status TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')),
    updated_at TEXT NOT NULL DEFAULT (to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')),
    PRIMARY KEY (owner_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS idx_finance_historical_document
    ON finance.historical_entries(owner_id, source_document_id);

CREATE TABLE IF NOT EXISTS finance.transaction_tags (
    owner_id UUID NOT NULL,
    transaction_id TEXT NOT NULL,
    tag TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (now()::text),
    PRIMARY KEY (owner_id, transaction_id, tag),
    FOREIGN KEY (owner_id, transaction_id)
        REFERENCES finance.transactions(owner_id, id) ON DELETE RESTRICT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_finance_transaction_tags_casefold
    ON finance.transaction_tags(owner_id, transaction_id, lower(tag));
CREATE INDEX IF NOT EXISTS idx_finance_transaction_tags_tag
    ON finance.transaction_tags(owner_id, lower(tag));

CREATE TABLE IF NOT EXISTS finance.pluggy_webhook_events (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    provider TEXT NOT NULL CHECK (provider = 'pluggy'),
    application_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    item_id TEXT,
    account_id TEXT,
    created_at_from TIMESTAMPTZ,
    transaction_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    status TEXT NOT NULL CHECK (status IN (
        'pending','processing','retry','processed','ignored','dead'
    )),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    available_at TIMESTAMPTZ NOT NULL,
    lease_owner TEXT,
    lease_expires_at TIMESTAMPTZ,
    received_at TIMESTAMPTZ NOT NULL,
    processed_at TIMESTAMPTZ,
    last_error TEXT,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, provider, application_id, event_id)
);
CREATE INDEX IF NOT EXISTS idx_finance_pluggy_events_ready
    ON finance.pluggy_webhook_events(owner_id, status, available_at, lease_expires_at);

CREATE TABLE IF NOT EXISTS finance.pluggy_webhook_attempts (
    owner_id UUID NOT NULL,
    id TEXT NOT NULL,
    event_row_id TEXT NOT NULL,
    attempt_no INTEGER NOT NULL CHECK (attempt_no > 0),
    worker_id TEXT NOT NULL,
    claimed_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ,
    outcome TEXT NOT NULL CHECK (outcome IN (
        'running','succeeded','retry_wait','dead','lease_expired'
    )),
    error_code TEXT,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, event_row_id, attempt_no),
    FOREIGN KEY (owner_id, event_row_id)
        REFERENCES finance.pluggy_webhook_events(owner_id, id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_finance_pluggy_attempts_event
    ON finance.pluggy_webhook_attempts(owner_id, event_row_id, attempt_no);

COMMIT;
