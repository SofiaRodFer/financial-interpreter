import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import styled from "styled-components";
import { documentsApi } from "./api";
import BillPaymentLinks from "./BillPaymentLinks";
import IntakeQueue from "./IntakeQueue";
import type { IntakeQueueEntry } from "./IntakeQueue";
import {
  clearDocumentIntakeKey,
  documentIntakeKey,
  recentDocumentIntakeIds,
  rememberDocumentIntake,
  forgetDocumentIntake,
} from "./document-intake-key";
import DrivePage from "./DrivePage";
import DriveMovePlanPanel from "./DriveMovePlanPanel";
import RulesPage from "./RulesPage";
import TargetsPage from "./TargetsPage";
import type {
  ClassificationUpdate,
  DocumentCategory,
  DocumentItem,
  DocumentStatus,
  DocumentTarget,
  DocumentType,
  ExtractedField,
  DocumentIntakeReceipt,
} from "./types";

const MAX_DOCUMENT_UPLOAD_BYTES = 20 * 1024 * 1024;
const SUPPORTED_DOCUMENT_FILE = /\.(pdf|png|jpe?g|xml)$/i;

const AppShell = styled.div`
  min-height: 100vh;
  color: ${({ theme }) => theme.colors.text};
  background: ${({ theme }) => theme.colors.canvas};
`;

const typeLabels: Record<DocumentType, string> = {
  unknown: "Não identificado",
  bill: "Fatura / conta",
  payment_receipt: "Comprovante de pagamento",
  bank_slip: "Boleto",
  nfe: "NF-e / DANFE",
  nfce: "NFC-e",
  nfse: "NFS-e",
  receipt: "Recibo",
  other: "Outro",
};

const categories: DocumentCategory[] = ["Contas", "Notas fiscais", "Outros"];

const emptyStatus: DocumentStatus = {
  ready: false,
  grouping_ready: false,
  storage_mode: "local",
  message: "Verificando acervo…",
};

function asClassification(document: DocumentItem): ClassificationUpdate {
  const classification = document.classification;
  return {
    document_type: classification.document_type,
    category: classification.category,
    target_name: classification.target_name,
    target_id: classification.target_id ?? "",
    period: classification.period,
    amount: classification.amount,
  };
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function formatDate(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("pt-BR", { dateStyle: "short" }).format(date);
}

function displayAmount(value: string): string {
  if (!value) return "Não identificado";
  return `R$ ${value.replace(".", ",")}`;
}

function destination(classification: ClassificationUpdate, targets: DocumentTarget[]): string[] {
  const mappedTarget = targets.find((item) => item.id === classification.target_id);
  const target = mappedTarget?.folder_label || classification.target_name.trim() || "Conta ou assunto a definir";
  const period = classification.period;
  if (!period) return ["Documentos", classification.category, target, "Período a confirmar"];
  const [year, month] = period.split("-");
  return ["Documentos", classification.category, target, year, month];
}

function extractionMessage(document: DocumentItem): string {
  if (document.extraction_state === "succeeded" && document.extracted_fields?.length) {
    if (document.classification.extraction_error?.startsWith("local_ocr_")) {
      return "A leitura local foi parcial. Confira todas as páginas no original antes de salvar.";
    }
    return "Leitura local concluída. Confira os valores e a evidência antes de salvar.";
  }
  if (document.extraction_state === "needs_password") {
    return "Este PDF está protegido por senha. A senha ainda não foi solicitada nem salva.";
  }
  if (document.extraction_state === "unsupported" && document.classification.extraction_error?.includes("ocr")) {
    if (document.classification.extraction_error === "local_ocr_not_configured") {
      return "Não encontrei texto embutido e a leitura local por OCR não está instalada neste ambiente. Classifique manualmente.";
    }
    return "Não foi possível ler texto suficiente por OCR local. Confira o original e classifique manualmente.";
  }
  if (document.extraction_state === "failed") {
    return "A leitura não foi concluída. O original foi preservado e você pode revisar os campos manualmente.";
  }
  return "Nenhum dado suficiente foi extraído. Confira o original e complete a classificação.";
}

function fieldLabel(field: ExtractedField): string {
  const names: Record<string, string> = {
    "document_type": "Tipo documental",
    "category": "Categoria sugerida",
    "issuer.name": "Emissor",
    "issuer.tax_id": "CNPJ/CPF do emissor",
    "competence": "Competência",
    "organization_period": "Mês de emissão",
    "amount": "Valor",
    "issued_on": "Data de emissão",
    "fiscal.access_key": "Chave de acesso da NF-e",
  };
  return names[field.field_key] ?? field.field_key;
}

export default function App({ sessionEmail, onSignOut }: { sessionEmail?: string; onSignOut?: () => void } = {}) {
  const [status, setStatus] = useState<DocumentStatus>(emptyStatus);
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [totalDocuments, setTotalDocuments] = useState(0);
  const [pendingDocuments, setPendingDocuments] = useState(0);
  const [loadingMore, setLoadingMore] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selected, setSelected] = useState<DocumentItem | null>(null);
  const [draft, setDraft] = useState<ClassificationUpdate | null>(null);
  const [scope, setScope] = useState<"inbox" | "library">("inbox");
  const [section, setSection] = useState<"documents" | "accounts" | "subjects" | "rules" | "drive">("documents");
  const [targets, setTargets] = useState<DocumentTarget[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [dragging, setDragging] = useState(false);
  const [intakeQueue, setIntakeQueue] = useState<IntakeQueueEntry[]>([]);
  const inputRef = useRef<HTMLInputElement>(null);
  const selectedIdRef = useRef<string | null>(null);

  const reloadTargets = useCallback(async () => {
    const configuration = await documentsApi.configurationStatus();
    if (!configuration.ready) {
      setTargets([]);
      return;
    }
    const [accounts, subjects] = await Promise.all([documentsApi.accounts(), documentsApi.subjects()]);
    setTargets([...accounts, ...subjects]);
  }, []);

  const refresh = useCallback(async (preferId?: string | null) => {
    const currentStatus = await documentsApi.status();
    setStatus(currentStatus);
    if (!currentStatus.ready) {
      setDocuments([]);
      setTotalDocuments(0);
      setPendingDocuments(0);
      selectedIdRef.current = null;
      setSelectedId(null);
      setSelected(null);
      setDraft(null);
      setTargets([]);
      return;
    }
    try { await reloadTargets(); } catch { setTargets([]); }
    const page = await documentsApi.list();
    const items = page.items;
    setDocuments(items);
    setTotalDocuments(page.total);
    setPendingDocuments(page.pending);
    const nextId = preferId ?? selectedIdRef.current;
    const next = items.find((item) => item.id === nextId) ?? items[0] ?? null;
    selectedIdRef.current = next?.id ?? null;
    setSelectedId(next?.id ?? null);
    if (next) {
      const detail = await documentsApi.get(next.id);
      setSelected(detail);
      setDraft(asClassification(detail));
    } else {
      setSelected(null);
      setDraft(null);
    }
  }, [reloadTargets]);

  useEffect(() => {
    refresh().catch((reason: unknown) => {
      setError(reason instanceof Error ? reason.message : "Não foi possível carregar os documentos.");
    });
  }, [refresh]);

  const visibleDocuments = useMemo(
    () => documents.filter((item) => scope === "library" || !item.classification.confirmed),
    [documents, scope],
  );
  const hasMore = documents.length < totalDocuments;
  const originalUrl = selected?.content_url ? `${selected.content_url}?v=${selected.sha256}` : "";
  const isHosted = status.storage_mode === "hosted";
  const contentAvailable = status.content_available !== false;
  const uploadsEnabled = status.uploads_enabled !== false;
  const classificationEnabled = status.classification_enabled !== false;
  const driveTestEnabled = status.drive_test_enabled !== false;
  const selectedTarget = targets.find((item) => item.id === draft?.target_id);
  const draftDirty = selected && draft
    ? JSON.stringify(draft) !== JSON.stringify(asClassification(selected))
    : false;
  const classificationReviewed = Boolean(selected?.classification.confirmed && !draftDirty);

  function updateIntakeEntry(id: string, updates: Partial<IntakeQueueEntry>) {
    setIntakeQueue((current) => current.map((entry) => entry.id === id ? { ...entry, ...updates } : entry));
  }

  function addIntakeEntries(entries: IntakeQueueEntry[]) {
    setIntakeQueue((current) => [...entries, ...current].slice(0, 24));
  }

  function applyReceipt(entryId: string, receipt: DocumentIntakeReceipt) {
    rememberDocumentIntake(receipt.id);
    updateIntakeEntry(entryId, {
      receiptId: receipt.id,
      stage: receipt.status,
      documentId: receipt.document_id ?? undefined,
      message: receipt.status === "queued"
        ? "Recebido pelo backend. A leitura local está aguardando processamento."
        : receipt.status === "completed"
          ? "Leitura concluída; confira a classificação sugerida."
          : receipt.status === "needs_attention"
            ? "O original foi preservado e precisa de revisão manual."
            : undefined,
    });
  }

  async function monitorIntake(entryId: string, receiptId: string) {
    for (let attempt = 0; attempt < 15; attempt += 1) {
      await new Promise((resolve) => window.setTimeout(resolve, 2000));
      try {
        const receipt = await documentsApi.intakeStatus(receiptId);
        applyReceipt(entryId, receipt);
        if (receipt.status === "completed") {
          await refresh(receipt.document_id ?? selectedIdRef.current);
          return;
        }
        if (receipt.status === "needs_attention") return;
      } catch {
        updateIntakeEntry(entryId, {
          message: "O envio foi confirmado, mas não consegui atualizar o estado agora. Tente verificar novamente.",
        });
        return;
      }
    }
    updateIntakeEntry(entryId, {
      message: "Recebido e ainda na fila. O processamento pode continuar enquanto o app estiver fechado.",
    });
  }

  async function submitHostedIntake(entry: IntakeQueueEntry): Promise<boolean> {
    if (!entry.file || !entry.idempotencyKey) {
      updateIntakeEntry(entry.id, { stage: "failed", message: "Não foi possível preparar uma chave segura para este envio." });
      return false;
    }
    updateIntakeEntry(entry.id, { stage: "uploading", message: "Enviando o original com segurança…" });
    let receipt: DocumentIntakeReceipt;
    try {
      receipt = await documentsApi.receiveIntake(entry.file, entry.idempotencyKey);
    } catch (reason) {
      updateIntakeEntry(entry.id, {
        stage: "failed",
        message: reason instanceof Error
          ? reason.message
          : "Não foi possível confirmar o envio. A próxima tentativa reutilizará a mesma chave.",
      });
      return false;
    }
    await clearDocumentIntakeKey(entry.file).catch(() => undefined);
    applyReceipt(entry.id, receipt);
    if (receipt.status === "queued") void monitorIntake(entry.id, receipt.id);
    if (receipt.status === "completed") {
      await refresh(receipt.document_id ?? selectedIdRef.current).catch((reason: unknown) => {
        setError(reason instanceof Error ? reason.message : "O arquivo foi recebido, mas a lista não atualizou.");
      });
    }
    return true;
  }

  async function retryIntake(entryId: string) {
    const entry = intakeQueue.find((item) => item.id === entryId);
    if (!entry) return;
    if (!entry.file) {
      updateIntakeEntry(entry.id, { message: "Selecione novamente o arquivo original para tentar o envio." });
      return;
    }
    setBusy(true);
    setError("");
    if (isHosted) {
      await submitHostedIntake(entry);
    } else {
      updateIntakeEntry(entry.id, { stage: "uploading", message: "Enviando novamente…" });
      try {
        const [result] = await documentsApi.upload([entry.file]);
        if (result?.status === "stored") {
          updateIntakeEntry(entry.id, { stage: "completed", documentId: result.id, message: "Arquivo salvo no acervo local." });
          await refresh(result.id).catch((reason: unknown) => {
            setError(reason instanceof Error ? reason.message : "O arquivo foi salvo, mas a lista não atualizou.");
          });
        } else {
          updateIntakeEntry(entry.id, { stage: "failed", message: result?.status === "failed" ? result.error : "O servidor não confirmou o arquivo." });
        }
      } catch (reason) {
        updateIntakeEntry(entry.id, { stage: "failed", message: reason instanceof Error ? reason.message : "Não foi possível enviar o arquivo." });
      }
    }
    setBusy(false);
  }

  async function checkIntake(entryId: string) {
    const entry = intakeQueue.find((item) => item.id === entryId);
    if (!entry?.receiptId) return;
    try {
      const receipt = await documentsApi.intakeStatus(entry.receiptId);
      applyReceipt(entry.id, receipt);
      if (receipt.status === "queued") void monitorIntake(entry.id, receipt.id);
      if (receipt.status === "completed") await refresh(receipt.document_id ?? selectedIdRef.current);
    } catch (reason) {
      updateIntakeEntry(entry.id, {
        message: reason instanceof Error ? reason.message : "Não foi possível consultar o estado do envio.",
      });
    }
  }

  useEffect(() => {
    const savedIds = recentDocumentIntakeIds();
    if (!savedIds.length) return;
    let active = true;
    void Promise.all(savedIds.map(async (id) => {
      try {
        return await documentsApi.intakeStatus(id);
      } catch {
        return null;
      }
    })).then((receipts) => {
      if (!active) return;
      const restored = receipts.filter((receipt): receipt is DocumentIntakeReceipt => receipt !== null).map((receipt) => ({
        id: receipt.id,
        fileName: receipt.original_name,
        receiptId: receipt.id,
        documentId: receipt.document_id ?? undefined,
        stage: receipt.status,
      }));
      setIntakeQueue((current) => {
        const currentReceiptIds = new Set(current.map((entry) => entry.receiptId ?? entry.id));
        return [...restored.filter((entry) => !currentReceiptIds.has(entry.id)), ...current].slice(0, 24);
      });
    });
    return () => { active = false; };
  }, []);

  async function selectDocument(id: string) {
    if (id === selectedId && selected) return;
    setError("");
    setMessage("");
    selectedIdRef.current = id;
    setSelectedId(id);
    setSelected(null);
    setDraft(null);
    try {
      const detail = await documentsApi.get(id);
      setSelected(detail);
      setDraft(asClassification(detail));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível abrir o documento.");
    }
  }

  async function loadMore() {
    if (loadingMore || !hasMore) return;
    setLoadingMore(true);
    setError("");
    try {
      const page = await documentsApi.list(100, documents.length);
      setDocuments((current) => [...current, ...page.items]);
      setTotalDocuments(page.total);
      setPendingDocuments(page.pending);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível carregar mais documentos.");
    } finally {
      setLoadingMore(false);
    }
  }

  async function receiveFiles(files: FileList | File[]) {
    if (!uploadsEnabled) {
      setMessage("O envio hospedado será habilitado quando o armazenamento remoto estiver conectado.");
      return;
    }
    const selectedFiles = Array.from(files);
    if (!selectedFiles.length) return;
    setBusy(true);
    setError("");
    setMessage(`Recebendo ${selectedFiles.length} arquivo(s)…`);
    if (isHosted) {
      try {
        const entries: IntakeQueueEntry[] = [];
        for (const file of selectedFiles) {
          if (file.size > MAX_DOCUMENT_UPLOAD_BYTES || !SUPPORTED_DOCUMENT_FILE.test(file.name)) {
            entries.push({
              id: crypto.randomUUID(),
              file,
              fileName: file.name,
              stage: "failed",
              message: file.size > MAX_DOCUMENT_UPLOAD_BYTES
                ? "Arquivo acima do limite de 20 MB."
                : "Formato não aceito. Envie PDF, PNG, JPEG ou XML.",
            });
          } else {
            entries.push({
              id: crypto.randomUUID(),
              file,
              fileName: file.name,
              idempotencyKey: await documentIntakeKey(file),
              stage: "waiting",
            });
          }
        }
        addIntakeEntries(entries);
        let accepted = 0;
        for (const entry of entries) {
          if (entry.stage !== "waiting") continue;
          if (await submitHostedIntake(entry)) accepted += 1;
        }
        setMessage(accepted
          ? `${accepted} arquivo(s) recebido(s). A leitura e a classificação seguem na fila para revisão.`
          : "Nenhum arquivo foi recebido. Confira o formato e o limite de tamanho.");
      } catch (reason) {
        setError(reason instanceof Error ? reason.message : "Não foi possível preparar os arquivos para envio.");
      } finally {
        setBusy(false);
        if (inputRef.current) inputRef.current.value = "";
      }
      return;
    }

    const entries = selectedFiles.map((file) => ({
      id: crypto.randomUUID(),
      file,
      fileName: file.name,
      stage: "uploading" as const,
    }));
    addIntakeEntries(entries);
    try {
      const results = await documentsApi.upload(selectedFiles);
      const successful = results.filter((item) => item.status === "stored");
      entries.forEach((entry, index) => {
        const result = results[index];
        if (!result) {
          updateIntakeEntry(entry.id, { stage: "failed", message: "O servidor não retornou o estado deste arquivo." });
        } else if (result.status === "stored") {
          updateIntakeEntry(entry.id, { stage: "completed", documentId: result.id, message: "Arquivo salvo no acervo local." });
        } else {
          updateIntakeEntry(entry.id, { stage: "failed", message: result.error });
        }
      });
      await refresh(successful[0]?.id ?? selectedId).catch((reason: unknown) => {
        setError(reason instanceof Error ? reason.message : "O envio foi concluído, mas a lista não atualizou.");
      });
      const rejected = results.filter((item) => item.status === "failed").length;
      setMessage(
        successful.length
          ? `${successful.length} arquivo(s) recebido(s)${rejected ? `; ${rejected} não aceito(s)` : ""}. Revise a classificação sugerida.`
          : "Nenhum arquivo foi recebido. Confira os formatos e o limite de tamanho.",
      );
    } catch (reason) {
      entries.forEach((entry) => updateIntakeEntry(entry.id, {
        stage: "failed",
        message: reason instanceof Error ? reason.message : "Não foi possível receber este arquivo.",
      }));
      setError(reason instanceof Error ? reason.message : "Não foi possível receber os arquivos.");
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  }

  async function saveClassification(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!classificationEnabled) return;
    if (!selected || !draft) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const updated = await documentsApi.revise(selected.id, draft, selected.revision);
      setSelected({
        ...updated,
        content_url: contentAvailable
          ? `/api/documents/${updated.id}/content`
          : null,
      });
      setDraft(asClassification(updated));
      setDocuments((current) => current.map((item) => item.id === updated.id ? updated : item));
      if (!selected.classification.confirmed) {
        setPendingDocuments((current) => Math.max(0, current - 1));
      }
      setMessage(isHosted
        ? "Classificação salva no acervo hospedado. O arquivo original permanece inalterado."
        : "Classificação salva nesta revisão. O original continua guardado localmente.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível salvar a revisão.");
    } finally {
      setBusy(false);
    }
  }

  function setDraftField<K extends keyof ClassificationUpdate>(key: K, value: ClassificationUpdate[K]) {
    setDraft((current) => current ? { ...current, [key]: value } : current);
  }

  function useRuleSuggestion() {
    const suggestion = selected?.rule_suggestion?.selected;
    if (!suggestion) return;
    setDraft((current) => current ? {
      ...current,
      category: suggestion.category,
      document_type: suggestion.document_type,
      target_id: suggestion.target_id,
      target_name: suggestion.target_name,
      period: suggestion.period ?? "",
    } : current);
    setMessage("Sugestão copiada para a revisão. Confira os campos e salve para confirmar.");
    setError("");
  }

  if (!status.ready) {
    return (
      <AppShell as="main" className="setup-page">
        <header className="setup-header">
          <a href="/" className="back-link">← Interpretador Financeiro</a>
          <span className="local-mark">● {isHosted ? "Backend hospedado" : "Dados locais"}</span>
        </header>
        <section className="setup-card">
          <div className="setup-icon" aria-hidden="true">▤</div>
          <p className="eyebrow">ACERVO DOCUMENTAL</p>
          <h1>{isHosted ? "Acervo hospedado indisponível" : "Prepare o espaço local"}</h1>
          <p>{isHosted ? status.message : "O banco financeiro existente continua intacto. Para ativar as tabelas novas, feche o app e execute este comando no terminal:"}</p>
          {!isHosted && <code>financial-interpreter init-documents</code>}
          {!isHosted && <p className="muted">A inicialização cria um backup do banco existente antes da migração. Nenhuma conexão com o Google Drive é feita nesta etapa.</p>}
          <button className="button secondary" onClick={() => refresh().catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "Falha ao verificar o acervo."))}>Verificar novamente</button>
          {error && <p className="alert error" role="alert">{error}</p>}
        </section>
      </AppShell>
    );
  }

  return (
    <AppShell className="document-app">
      <header className="app-chrome">
        <div className="brand-lockup">
          <span className="brand-mark" aria-hidden="true">F</span>
          <div><strong>Interpretador Financeiro</strong><small>Documentos pessoais</small></div>
        </div>
        <div className="chrome-actions">
          {onSignOut ? (
            <div className="auth-session-mark">
              <span>{sessionEmail ?? "Conta autenticada"}</span>
              <button type="button" onClick={onSignOut}>Sair</button>
            </div>
          ) : <span className="local-mark"><i /> Somente local</span>}
          <a href="/" className="back-link">← Transações</a>
        </div>
      </header>

      <div className="app-layout">
        <aside className="sidebar" aria-label="Navegação principal">
          <p className="sidebar-label">ACERVO</p>
          <button className={`side-link ${section === "documents" && scope === "inbox" ? "active" : ""}`} onClick={() => { setSection("documents"); setScope("inbox"); void refresh(selectedIdRef.current); }}>
            <span aria-hidden="true">⇣</span> Caixa de entrada <b>{pendingDocuments}</b>
          </button>
          <button className={`side-link ${section === "documents" && scope === "library" ? "active" : ""}`} onClick={() => { setSection("documents"); setScope("library"); void refresh(selectedIdRef.current); }}>
            <span aria-hidden="true">▤</span> Biblioteca
          </button>
          <div className="sidebar-divider" />
          <p className="sidebar-label">CONFIGURAÇÃO</p>
          <button className={`side-link ${section === "accounts" ? "active" : ""}`} onClick={() => { setSection("accounts"); void reloadTargets(); }}><span aria-hidden="true">◷</span> Contas recorrentes</button>
          <button className={`side-link ${section === "subjects" ? "active" : ""}`} onClick={() => { setSection("subjects"); void reloadTargets(); }}><span aria-hidden="true">▤</span> Assuntos</button>
          <button className={`side-link ${section === "rules" ? "active" : ""}`} onClick={() => setSection("rules")}><span aria-hidden="true">⌁</span> Regras por exemplo</button>
          <button className={`side-link ${section === "drive" ? "active" : ""}`} disabled={!driveTestEnabled} title={!driveTestEnabled ? "A conexão com Drive ainda não está habilitada no backend hospedado." : undefined} onClick={() => setSection("drive")}><span aria-hidden="true">↗</span> Google Drive (teste)</button>
          <div className="sidebar-bottom"><span className="privacy-dot" />{isHosted ? "Metadados no PostgreSQL" : "Arquivos guardados neste Mac"}</div>
        </aside>

        <main className="main-content">
          {section === "accounts" || section === "subjects" ? <TargetsPage kind={section === "accounts" ? "account" : "subject"} labelProfilesEnabled={status.label_profiles_enabled !== false} /> : section === "rules" ? <RulesPage onOpenTargets={(kind) => setSection(kind)} ruleExecutionEnabled={status.rule_execution_enabled !== false} labelProfilesEnabled={status.label_profiles_enabled !== false} /> : section === "drive" ? <DrivePage /> : <>
          <div className="page-heading">
            <div>
              <p className="eyebrow">DOCUMENTOS · {scope === "inbox" ? "REVISÃO" : "ACERVO"}</p>
              <h1>{scope === "inbox" ? "Caixa de entrada" : "Biblioteca"}</h1>
              <p className="heading-subtitle">
                {scope === "inbox"
                ? `${pendingDocuments} documento(s) aguardando sua revisão`
                  : `${totalDocuments} documento(s) no ${isHosted ? "acervo hospedado" : "acervo local"}`}
              </p>
            </div>
            <label className={`upload-button ${busy || !uploadsEnabled ? "disabled" : ""}`} title={!uploadsEnabled ? "O envio hospedado ainda não está conectado." : undefined}>
              <span aria-hidden="true">＋</span> {uploadsEnabled ? "Adicionar arquivos" : "Envio ainda indisponível"}
              <input
                ref={inputRef}
                type="file"
                accept=".pdf,.png,.jpg,.jpeg,.xml,application/pdf,image/png,image/jpeg,application/xml,text/xml"
                multiple
                disabled={busy || !uploadsEnabled}
                onChange={(event) => event.target.files && void receiveFiles(event.target.files)}
              />
            </label>
          </div>

          <div
            className={`drop-strip ${dragging ? "dragging" : ""}`}
            onDragOver={(event) => { event.preventDefault(); if (uploadsEnabled) setDragging(true); }}
            onDragLeave={() => setDragging(false)}
            onDrop={(event) => { event.preventDefault(); setDragging(false); if (uploadsEnabled) void receiveFiles(event.dataTransfer.files); }}
          >
            <span className="drop-icon" aria-hidden="true">⇧</span>
            <div><strong>{uploadsEnabled ? "Arraste PDFs, fotos ou XML de NF-e" : "Acervo hospedado em modo de leitura"}</strong><small>{uploadsEnabled ? "PDF, PNG, JPEG ou XML · até 20 MB por arquivo" : "Upload e armazenamento binário ainda não estão conectados."}</small></div>
            <span className="drop-local">{isHosted ? "Somente leitura" : "Leitura local"}</span>
          </div>

          {(message || error) && <div className={`alert ${error ? "error" : "success"}`} role={error ? "alert" : "status"}>{error || message}</div>}
          <IntakeQueue
            entries={intakeQueue}
            hosted={isHosted}
            busy={busy}
            onRetry={(id) => void retryIntake(id)}
            onCheck={(id) => void checkIntake(id)}
            onDismiss={(id) => {
              const entry = intakeQueue.find((item) => item.id === id);
              if (entry?.receiptId) forgetDocumentIntake(entry.receiptId);
              setIntakeQueue((current) => current.filter((item) => item.id !== id));
            }}
          />

          <div className="document-queue" aria-label="Documentos recebidos">
            {visibleDocuments.length ? visibleDocuments.map((document) => (
              <button
                className={`queue-card ${selectedId === document.id ? "selected" : ""}`}
                key={document.id}
                onClick={() => void selectDocument(document.id)}
                aria-pressed={selectedId === document.id}
              >
                <span className="file-icon" aria-hidden="true">{document.mime_type === "application/pdf" ? "PDF" : document.mime_type.includes("image") ? "IMG" : "XML"}</span>
                <span className="queue-main"><strong title={document.name}>{document.name}</strong><small>{typeLabels[document.classification.document_type]} · {displayAmount(document.classification.amount)} · {formatDate(document.created_at)}</small></span>
                <span className={`queue-status ${document.classification.confirmed ? "done" : "pending"}`}>{document.classification.confirmed ? "Revisado" : "Revisar"}</span>
              </button>
            )) : (
                <div className="empty-queue">
                  <span aria-hidden="true">✓</span>
                <div><strong>{scope === "inbox" ? "Sua caixa está em dia" : "Nenhum documento no acervo"}</strong><small>{scope === "inbox" ? (uploadsEnabled ? "Arquivos novos aparecerão aqui para revisão." : "Nenhum documento aguarda revisão nesta conta.") : (uploadsEnabled ? "Adicione PDFs, fotos ou XML para começar." : "O acervo hospedado ainda não recebeu documentos.")}</small></div>
              </div>
            )}
          </div>
          {hasMore && <div className="load-more"><button type="button" onClick={() => void loadMore()} disabled={loadingMore}>{loadingMore ? "Carregando…" : `Carregar mais (${documents.length} de ${totalDocuments})`}</button></div>}

          {selected && draft && (
            <section className="review-workspace" aria-label="Revisão lado a lado">
              <div className="source-column">
                <div className="section-heading"><div><p className="step-label">ORIGINAL</p><h2>Documento recebido</h2></div><span className="file-size">{formatBytes(selected.size_bytes)}</span></div>
                <div className="source-preview">
                  {!contentAvailable || !originalUrl ? (
                    <div className="source-unavailable"><span aria-hidden="true">▤</span><strong>Conteúdo original não disponível</strong><small>O banco hospedado tem metadados e classificação. O armazenamento seguro dos bytes ainda será conectado.</small></div>
                  ) : selected.mime_type === "application/pdf" ? (
                    <iframe src={originalUrl} title={`Prévia de ${selected.name}`} />
                  ) : selected.mime_type.startsWith("image/") ? (
                    <img src={originalUrl} alt={`Prévia de ${selected.name}`} />
                  ) : (
                    <div className="xml-preview"><span aria-hidden="true">&lt;/&gt;</span><strong>Arquivo XML fiscal</strong><small>O conteúdo original é preservado. A prévia textual não é aberta no navegador.</small><a href={originalUrl}>Baixar original</a></div>
                  )}
                </div>
                <div className="extraction-card">
                  <div className="extraction-heading"><span className="reader-mark">✦</span><div><strong>{isHosted ? "Extração registrada" : "Leitura local"}</strong><small>{selected.extraction_state === "succeeded" ? "Concluída" : selected.extraction_state === "needs_password" ? "Aguardando senha" : "Revisão manual"}</small></div></div>
                  <p>{isHosted ? "Os campos desta extração foram registrados no backend e permanecem disponíveis para consulta." : extractionMessage(selected)}</p>
                  {selected.extracted_fields?.length ? (
                    <div className="evidence-list">
                      {selected.extracted_fields.slice(0, 5).map((field, index) => (
                        <div className="evidence-row" key={`${field.field_key}-${index}`}><span>{fieldLabel(field)}</span><strong>{field.normalized_value}</strong><small>{field.evidence}</small></div>
                      ))}
                    </div>
                  ) : null}
                </div>
              </div>

              <div className="classification-column">
                <div className="section-heading"><div><p className="step-label">{classificationEnabled ? (isHosted ? "CLASSIFICAÇÃO ATUAL" : "SUGESTÃO LOCAL") : "METADADOS"}</p><h2>{draft.category === "Contas" ? "Classificar conta" : "Classificar documento"}</h2></div><span className={`review-pill ${classificationReviewed ? "done" : "pending"}`}>{classificationReviewed ? "Revisado" : draftDirty && selected.classification.confirmed ? "Alterações pendentes" : "Pendente"}</span></div>
                {selected.rule_suggestion?.status === "suggested" && selected.rule_suggestion.selected && <div className="rule-suggestion-card"><div><span>{isHosted ? "REGRA · SUGESTÃO" : "REGRA LOCAL · SUGESTÃO"}</span><strong>{selected.rule_suggestion.selected.target_name} · pasta “{selected.rule_suggestion.selected.folder_label}”</strong><small>{selected.rule_suggestion.candidates.filter((item) => item.decision === "match").map((item) => `${item.rule_name} v${item.rule_version}`).join(" · ")}</small></div><p>{selected.rule_suggestion.selected.destination_preview?.join(" / ") ?? "Conta reconhecida; período ainda precisa ser confirmado."}</p>{!selected.rule_suggestion.selected.strong_identity && <small className="rule-suggestion-warning">Esta regra não tem identidade forte. Revise com atenção.</small>}<button className="button secondary" type="button" disabled={!classificationEnabled} onClick={useRuleSuggestion}>Usar na revisão</button></div>}
                {selected.rule_suggestion?.status === "conflict" && <div className="rule-warning" role="alert">Regras publicadas encontraram destinos diferentes: {selected.rule_suggestion.candidates.map((item) => item.rule_name).join(", ")}. Escolha a classificação manualmente.</div>}
                {selected.rule_suggestion?.status === "needs_data" && <div className="rule-warning">Uma regra publicada depende de campos que não foram encontrados nesta leitura. Revise a evidência e classifique manualmente.</div>}
                {selected.decision?.approval_kind === "human" && <p className="rule-help">Esta classificação está registrada como uma decisão {isHosted ? "confirmada" : "local confirmada"}{selected.decision.result.suggestion_applied ? " a partir de uma sugestão de regra" : " por revisão manual"}.</p>}
                <p className="review-instruction">{classificationEnabled ? "Confira os dados encontrados e corrija o que precisar. Nada será enviado ao Drive ao salvar." : "Metadados disponíveis para consulta. A edição da classificação será habilitada junto com a composição hospedada de documentos."}</p>
                <form className="classification-form" onSubmit={(event) => void saveClassification(event)}>
                  <label>Tipo documental
                    <select disabled={!classificationEnabled} value={draft.document_type} onChange={(event) => setDraftField("document_type", event.target.value as DocumentType)}>
                      {(Object.keys(typeLabels) as DocumentType[]).map((type) => <option value={type} key={type}>{typeLabels[type]}</option>)}
                    </select>
                  </label>
                  <label>Categoria
                    <select disabled={!classificationEnabled} value={draft.category} onChange={(event) => setDraft((current) => current ? { ...current, category: event.target.value as DocumentCategory, target_id: "", target_name: "", period: "" } : current)}>
                      {categories.map((category) => <option value={category} key={category}>{category}</option>)}
                    </select>
                  </label>
                  <label className="full-field">{draft.category === "Contas" ? "Conta recorrente" : "Assunto"}
                    <select disabled={!classificationEnabled} value={draft.target_id} onChange={(event) => {
                      const target = targets.find((item) => item.id === event.target.value);
                      setDraft((current) => current ? { ...current, target_id: target?.id ?? "", target_name: target?.name ?? "" } : current);
                    }}>
                      <option value="">Sem vínculo com cadastro</option>
                      {targets.filter((item) => item.category === draft.category && item.active).map((item) => <option value={item.id} key={item.id}>{item.name} · pasta “{item.folder_label}”</option>)}
                      {draft.target_id && (!selectedTarget || !selectedTarget.active || selectedTarget.category !== draft.category) && <option value={draft.target_id}>{draft.target_name} · cadastro inativo ou incompatível</option>}
                    </select>
                    {!draft.target_id && <input disabled={!classificationEnabled} value={draft.target_name} maxLength={120} placeholder={draft.category === "Contas" ? "Ex.: Energia · Casa" : "Ex.: Móveis da sala"} onChange={(event) => setDraftField("target_name", event.target.value)} />}
                  </label>
                  <label>{draft.category === "Contas" ? "Competência" : "Mês do documento"}
                    <input disabled={!classificationEnabled} type="month" value={draft.period} onChange={(event) => setDraftField("period", event.target.value)} />
                  </label>
                  <label>Valor lido
                    <input disabled={!classificationEnabled} inputMode="decimal" value={draft.amount} placeholder="Ex.: 184,90" onChange={(event) => setDraftField("amount", event.target.value)} />
                  </label>

                  <div className="destination-preview full-field">
                    <span>DESTINO LÓGICO PREVISTO</span>
                    <strong>{destination(draft, targets).join(" / ")}</strong>
                    <small>Competência de contas usa o mês indicado na fatura; o nome da pasta ainda não foi conectado ao Drive.</small>
                  </div>

                  <DriveMovePlanPanel
                    document={selected}
                    enabled={status.drive_move_enabled === true}
                    classificationDirty={Boolean(draftDirty)}
                  />

                  <div className="form-actions full-field">
                    <span className="local-only">● {classificationEnabled ? (isHosted ? "Classificação hospedada" : "Salvo somente neste Mac") : "Somente leitura"}</span>
                    <button className="save-button" type="submit" disabled={busy || !classificationEnabled}>{busy ? "Salvando…" : "Salvar classificação"}</button>
                  </div>
                </form>
                <div className="review-footnote"><strong>Histórico preservado</strong><span>{classificationEnabled ? "Salvar cria uma nova revisão e mantém a sugestão original e o arquivo recebido." : "A revisão é exibida sem alterar o registro hospedado."}</span></div>
                <BillPaymentLinks
                  selected={selected}
                  documents={documents}
                  ready={status.grouping_ready}
                  busy={busy}
                  onRefresh={refresh}
                  onMessage={setMessage}
                  onError={setError}
                />
              </div>
            </section>
          )}
          </>}
        </main>
      </div>
    </AppShell>
  );
}
