export type DocumentCategory = "Contas" | "Notas fiscais" | "Outros";

export type DocumentType =
  | "unknown"
  | "bill"
  | "payment_receipt"
  | "bank_slip"
  | "nfe"
  | "nfce"
  | "nfse"
  | "receipt"
  | "other";

export type Classification = {
  document_type: DocumentType;
  category: DocumentCategory;
  target_name: string;
  target_id?: string;
  competence: string;
  organization_period: string;
  period: string;
  amount: string;
  confirmed: boolean;
  extraction_state: string;
  extraction_error: string | null;
};

export type FieldOrigin = {
  method?: string;
  extractor_id?: string;
  extractor_version?: string;
  quality?: string;
  evidence?: string | null;
  confirmed?: boolean;
};

export type ExtractedField = {
  field_key: string;
  raw_value: string;
  normalized_value: string;
  method: string;
  quality: string;
  evidence: string;
  validation_flags: string[];
};

export type LabelProfileField = {
  field_key: string;
  label: string;
  capture: "same_line_after_label" | "next_nonempty_line";
};
export type LabelProfile = { schema_version: 1; fields: LabelProfileField[] };
export type LabelProfileSummary = {
  target_id: string;
  revision: number;
  current_version: number;
  enabled: boolean;
  draft: LabelProfile | null;
  draft_hash: string | null;
  published: LabelProfile | null;
  published_hash: string | null;
};
export type LabelProfileTest = {
  id: string;
  passed: boolean;
  document_id: string;
  fields: ExtractedField[];
  diagnostics: { field_key: string; status: "found" | "not_found" | "ambiguous" | "too_many_matches" }[];
  profile_hash: string;
  source_fingerprint: string;
};
export type LabelProfileFields = {
  fields: ExtractedField[];
  diagnostics: { field_key: string; status: string }[];
  version: number;
  profile_hash: string | null;
};
export type SourceText = {
  text: string;
  extractor_id: string;
  extractor_version: string;
  sha256: string;
};

export type DocumentItem = {
  id: string;
  name: string;
  mime_type: string;
  size_bytes: number;
  sha256: string;
  revision: number;
  ingest_state: string;
  extraction_state: string;
  created_at: string;
  updated_at: string;
  source_count: number;
  classification: Classification;
  field_origins: Record<string, FieldOrigin>;
  extracted_fields?: ExtractedField[];
  content_url?: string | null;
  duplicate?: boolean;
  rule_suggestion?: RuleSuggestion | null;
  decision?: {
    id: string;
    result: { suggestion_applied?: boolean };
    approval_kind: "human" | "authorized_rule";
  } | null;
  bill_payment_groups?: BillPaymentGroup[];
};

export type BillPaymentGroupMember = {
  document_id: string;
  name: string;
  revision: number;
  role: "bill" | "payment_receipt";
  document_type: DocumentType;
  target_id: string;
  target_name: string;
  competence: string;
};

export type BillPaymentGroup = {
  id: string;
  revision: number;
  kind: "bill_payment";
  account_id: string | null;
  competence: string | null;
  status: "active" | "closed";
  members: BillPaymentGroupMember[];
};

export type RuleSuggestion = {
  status: "suggested" | "conflict" | "needs_data" | "no_match";
  ruleset_hash: string;
  candidates: { rule_id: string; rule_name: string; rule_version: number; decision: string; warning?: string }[];
  selected: null | {
    category: DocumentCategory;
    document_type: DocumentType;
    target_id: string;
    target_name: string;
    folder_label: string;
    period: string | null;
    period_field: string;
    destination_preview: string[] | null;
    rule_ids: string[];
    rule_versions: { rule_id: string; version: number; hash: string }[];
    strong_identity: boolean;
  };
  requires_human_confirmation: true;
  automatic_archive: false;
};

export type DocumentStatus = {
  ready: boolean;
  grouping_ready: boolean;
  storage_mode?: "local" | "hosted";
  uploads_enabled?: boolean;
  classification_enabled?: boolean;
  content_available?: boolean;
  rule_execution_enabled?: boolean;
  label_profiles_enabled?: boolean;
  drive_test_enabled?: boolean;
  drive_move_enabled?: boolean;
  message: string;
};

export type DriveMovePlanPreview = {
  plan_id: string;
  plan_item_id: string;
  plan_hash: string;
  document_id: string;
  document_revision: number;
  document_name: string;
  source_folder_id: string;
  source_folder_name: string;
  category: DocumentCategory;
  target_name: string;
  period: string;
  target_path: string[];
  expires_at: string;
};

export type DriveMoveApprovalResult = {
  job_id: string;
  status: string;
  created: boolean;
  plan_id: string;
  plan_item_id: string;
};

export type DriveTestStatus = {
  ready: boolean;
  client_configured: boolean;
  connected: boolean;
  expected_email?: string | null;
  status?: string;
  account_email?: string | null;
  root_folder_id?: string | null;
  root_name?: string | null;
  revision: number;
  scope: "read_only";
  scope_url: string;
  write_test_authorized?: boolean;
  write_scope_url?: string;
  message: string;
};

export type DriveTestAttempt = {
  id: string;
  status: "authorizing" | "verifying" | "testing" | "succeeded" | "failed";
  message: string;
  result: null | {
    account_email: string;
    root_name: string;
    root_folder_id: string;
    direct_children_checked?: number;
    read_only?: true;
    synthetic_file_id?: string;
    synthetic_file_name?: string;
    trashed?: boolean;
    synthetic_content_verified?: true;
    synthetic_content_sha256?: string;
    synthetic_content_size_bytes?: number;
    synthetic_organization_path?: string[];
    synthetic_moved_and_verified?: true;
    synthetic_restored_to_root?: true;
    write_scope_authorized?: true;
  };
};

export type DriveTestChild = {
  id: string;
  name: string;
  mime_type: string;
  size_bytes: number | null;
  modified_time: string | null;
};

export type DriveTestChildren = {
  root_name: string;
  items: DriveTestChild[];
  next_page_token: string | null;
};

export type DocumentTarget = {
  id: string;
  kind: "account" | "subject";
  name: string;
  category: DocumentCategory;
  active: boolean;
  revision: number;
  folder_label: string;
  destination_version: number;
  period_layout: "YYYY/MM";
  destination_sample: string[];
  drive_configured: boolean;
};

export type RuleCondition = { field: string; op: "eq" | "in" | "contains" | "exists"; value?: string; values?: string[] };
export type DocumentRule = {
  schema_version: 1;
  name: string;
  document_types: DocumentType[];
  any_of: { all_of: RuleCondition[] }[];
  actions: { account_id?: string; subject_id?: string; document_category: DocumentCategory };
  period_strategy: { kind: "explicit_field"; field: "competence" | "organization_period" | "issued_on" };
  automatic_archive: false;
  example_document_ids: string[];
};
export type RuleSummary = {
  id: string;
  name: string;
  revision: number;
  current_version: number;
  enabled: boolean;
  draft: DocumentRule | null;
  draft_hash: string | null;
  published: DocumentRule | null;
  published_hash: string | null;
  last_test_at: string | null;
  automatic_archive: false;
};
export type RuleTestItem = {
  document_id: string;
  name: string;
  decision: "match" | "no_match" | "needs_data";
  document_type: DocumentType | "unknown";
  groups: { state: "true" | "false" | "unknown"; conditions: { field: string; op: string; state: "true" | "false" | "unknown"; expected?: string | string[]; actual?: string | null; evidence?: string | null; method?: string | null }[] }[];
  period: string | null;
  destination_preview: string[] | null;
  strong_identity: boolean;
  automatic_archive: false;
};
export type RuleTestResult = {
  id: string;
  positive_passed: boolean;
  negative_passed: boolean;
  can_publish: boolean;
  positive: RuleTestItem[];
  negative: RuleTestItem[];
  warnings: string[];
};

export type ConfigurationStatus = { ready: boolean; message: string };

export type UploadItem =
  | (DocumentItem & { status: "stored" })
  | { status: "failed"; name: string; error: string };

export type DocumentIntakeStatus = "receiving" | "queued" | "completed" | "needs_attention";

export type DocumentIntakeReceipt = {
  id: string;
  status: DocumentIntakeStatus;
  original_name: string;
  document_id: string | null;
  job_id: string | null;
  created_at: string;
  updated_at: string;
  deduplicated: boolean;
};

export type ClassificationUpdate = {
  document_type: DocumentType;
  category: DocumentCategory;
  target_name: string;
  target_id: string;
  period: string;
  amount: string;
};
