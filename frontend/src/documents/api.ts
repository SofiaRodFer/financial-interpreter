import type {
  ClassificationUpdate,
  ConfigurationStatus,
  DocumentTarget,
  DriveTestAttempt,
  DriveTestChildren,
  DriveTestStatus,
  BillPaymentGroup,
  DocumentRule,
  RuleSummary,
  RuleTestResult,
  DocumentItem,
  DocumentIntakeReceipt,
  DocumentStatus,
  DriveMoveApprovalResult,
  DriveMovePlanPreview,
  LabelProfile,
  LabelProfileFields,
  LabelProfileSummary,
  LabelProfileTest,
  SourceText,
  UploadItem,
} from "./types";
import { apiAccessToken } from "../shared/api-access";
import { apiUrl } from "../shared/api-base";

type ApiErrorBody = { detail?: string };

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  const accessToken = await apiAccessToken();
  if (accessToken) headers.set("Authorization", `Bearer ${accessToken}`);
  const response = await fetch(apiUrl(path), { ...init, headers });
  if (!response.ok) {
    let message = `Falha ao conversar com o app (${response.status})`;
    try {
      const body = (await response.json()) as ApiErrorBody;
      if (body.detail) message = body.detail;
    } catch {
      // A resposta pode ser vazia ou não JSON.
    }
    throw new Error(message);
  }
  return (await response.json()) as T;
}

export const documentsApi = {
  status: () => request<DocumentStatus>("/api/documents/status"),
  configurationStatus: () => request<ConfigurationStatus>("/api/documents/configuration/status"),
  accounts: async () => (await request<{ items: DocumentTarget[] }>("/api/documents/accounts")).items,
  subjects: async () => (await request<{ items: DocumentTarget[] }>("/api/documents/subjects")).items,
  createTarget: (kind: "account" | "subject", payload: { name: string; category: string; folder_label: string; allow_shared_destination: boolean }) =>
    request<DocumentTarget>(`/api/documents/${kind === "account" ? "accounts" : "subjects"}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  updateTarget: (kind: "account" | "subject", id: string, payload: { name: string; category: string; folder_label: string; active: boolean; expected_revision: number; allow_shared_destination: boolean }) =>
    request<DocumentTarget>(`/api/documents/${kind === "account" ? "accounts" : "subjects"}/${encodeURIComponent(id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  list: async (limit = 100, offset = 0) => {
    return request<{ items: DocumentItem[]; total: number; pending: number; limit: number; offset: number }>(
      `/api/documents?limit=${limit}&offset=${offset}`,
    );
  },
  get: (id: string) => request<DocumentItem>(`/api/documents/${encodeURIComponent(id)}`),
  sourceText: (id: string) => request<SourceText>(`/api/documents/${encodeURIComponent(id)}/text`),
  upload: async (files: File[]) => {
    const form = new FormData();
    for (const file of files) form.append("files", file, file.name);
    const result = await request<{ items: UploadItem[] }>("/api/documents/upload", {
      method: "POST",
      body: form,
    });
    return result.items;
  },
  receiveIntake: (file: File, idempotencyKey: string) => {
    const filename = file.name.split(/[\\/]/).pop() || "documento";
    return request<DocumentIntakeReceipt>(
      `/api/document-intakes?filename=${encodeURIComponent(filename)}`,
      {
        method: "POST",
        headers: {
          "Content-Type": file.type || "application/octet-stream",
          "Idempotency-Key": idempotencyKey,
        },
        body: file,
      },
    );
  },
  intakeStatus: (id: string) =>
    request<DocumentIntakeReceipt>(`/api/document-intakes/${encodeURIComponent(id)}`),
  revise: (id: string, classification: ClassificationUpdate, expectedRevision: number) =>
    request<DocumentItem>(`/api/documents/${encodeURIComponent(id)}/classification`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...classification, expected_revision: expectedRevision }),
    }),
  createPaymentGroup: (id: string, payload: {
    related_document_id: string;
    expected_revision: number;
    related_expected_revision: number;
    confirm: true;
  }) => request<BillPaymentGroup>(`/api/documents/${encodeURIComponent(id)}/payment-groups`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }),
  addPaymentGroupMember: (id: string, groupId: string, payload: {
    related_document_id: string;
    expected_revision: number;
    related_expected_revision: number;
    expected_group_revision: number;
    confirm: true;
  }) => request<BillPaymentGroup>(`/api/documents/${encodeURIComponent(id)}/payment-groups/${encodeURIComponent(groupId)}/members`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }),
  removePaymentGroupMember: (id: string, groupId: string, relatedDocumentId: string, expectedGroupRevision: number) =>
    request<BillPaymentGroup>(`/api/documents/${encodeURIComponent(id)}/payment-groups/${encodeURIComponent(groupId)}/members/${encodeURIComponent(relatedDocumentId)}`, {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ expected_group_revision: expectedGroupRevision }),
    }),
  driveTestStatus: () => request<DriveTestStatus>("/api/documents/drive-test/status"),
  connectDriveTest: (payload: { expected_email: string; folder_reference: string; expected_revision: number; confirm_account_scope: boolean }) =>
    request<{ operation_id: string; status: "authorizing" }>("/api/documents/drive-test/connect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  driveTestAttempt: (operationId: string) => request<DriveTestAttempt>(`/api/documents/drive-test/connect/${encodeURIComponent(operationId)}`),
  driveSyntheticFileTest: (payload: { expected_revision: number; confirm_write_scope: boolean; confirm_synthetic_file: boolean }) =>
    request<{ operation_id: string; status: "authorizing" }>("/api/documents/drive-test/synthetic-file-test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  driveTestChildren: (pageToken?: string | null) => request<DriveTestChildren>(`/api/documents/drive-test/children${pageToken ? `?page_token=${encodeURIComponent(pageToken)}` : ""}`),
  createDriveMovePreview: (documentId: string, expectedRevision: number) =>
    request<DriveMovePlanPreview>(`/api/documents/${encodeURIComponent(documentId)}/drive-move-plan/preview`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ expected_revision: expectedRevision }),
    }),
  approveDriveMovePlan: (preview: DriveMovePlanPreview) =>
    request<DriveMoveApprovalResult>(`/api/documents/drive-move-plans/${encodeURIComponent(preview.plan_id)}/${encodeURIComponent(preview.plan_item_id)}/approve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ plan_hash: preview.plan_hash }),
    }),
};

export const rulesApi = {
  list: async () => (await request<{ items: RuleSummary[] }>("/api/documents/rules")).items,
  create: (rule: DocumentRule) => request<RuleSummary>("/api/documents/rules", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(rule),
  }),
  update: (id: string, expectedRevision: number, rule: DocumentRule) => request<RuleSummary>(`/api/documents/rules/${encodeURIComponent(id)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_revision: expectedRevision, rule }),
  }),
  test: (id: string, payload: { expected_revision: number; draft_hash: string; positive_document_ids: string[]; negative_document_ids: string[] }) => request<RuleTestResult>(`/api/documents/rules/${encodeURIComponent(id)}/test`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }),
  publish: (id: string, expectedRevision: number, testRunId: string) => request<RuleSummary>(`/api/documents/rules/${encodeURIComponent(id)}/publish`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_revision: expectedRevision, test_run_id: testRunId }),
  }),
  setEnabled: (id: string, expectedRevision: number, enabled: boolean) => request<RuleSummary>(`/api/documents/rules/${encodeURIComponent(id)}/activation`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_revision: expectedRevision, enabled }),
  }),
  labelProfile: (targetId: string) => request<LabelProfileSummary>(`/api/documents/targets/${encodeURIComponent(targetId)}/label-profile`),
  saveLabelProfile: (targetId: string, expectedRevision: number, profile: LabelProfile) => request<LabelProfileSummary>(`/api/documents/targets/${encodeURIComponent(targetId)}/label-profile`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_revision: expectedRevision, profile }),
  }),
  testLabelProfile: (targetId: string, expectedRevision: number, draftHash: string, documentId: string) => request<LabelProfileTest>(`/api/documents/targets/${encodeURIComponent(targetId)}/label-profile/test`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_revision: expectedRevision, draft_hash: draftHash, document_id: documentId }),
  }),
  publishLabelProfile: (targetId: string, expectedRevision: number, testRunId: string) => request<LabelProfileSummary>(`/api/documents/targets/${encodeURIComponent(targetId)}/label-profile/publish`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_revision: expectedRevision, test_run_id: testRunId }),
  }),
  setLabelProfileEnabled: (targetId: string, expectedRevision: number, enabled: boolean) => request<LabelProfileSummary>(`/api/documents/targets/${encodeURIComponent(targetId)}/label-profile/activation`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_revision: expectedRevision, enabled }),
  }),
  labelProfileFields: (documentId: string, targetId: string) => request<LabelProfileFields>(`/api/documents/documents/${encodeURIComponent(documentId)}/label-profile-fields?target_id=${encodeURIComponent(targetId)}`),
};
