import { useCallback, useEffect, useState } from "react";
import { documentsApi } from "./api";
import type { DriveTestAttempt, DriveTestChildren, DriveTestStatus } from "./types";

const initialStatus: DriveTestStatus = {
  ready: false,
  client_configured: false,
  connected: false,
  revision: 0,
  scope: "read_only",
  scope_url: "https://www.googleapis.com/auth/drive.metadata.readonly",
  message: "Verificando configuração…",
};

function formatSize(value: number | null): string {
  if (value === null) return "Pasta";
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(0)} KB`;
  return `${(value / 1024 / 1024).toFixed(1)} MB`;
}

export default function DrivePage() {
  const [status, setStatus] = useState(initialStatus);
  const [email, setEmail] = useState("");
  const [folder, setFolder] = useState("");
  const [confirmedScope, setConfirmedScope] = useState(false);
  const [confirmedWriteScope, setConfirmedWriteScope] = useState(false);
  const [confirmedSyntheticFile, setConfirmedSyntheticFile] = useState(false);
  const [attempt, setAttempt] = useState<DriveTestAttempt | null>(null);
  const [listing, setListing] = useState<DriveTestChildren | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    const current = await documentsApi.driveTestStatus();
    setStatus(current);
    if (current.connected) {
      setEmail(current.account_email ?? "");
      setFolder(current.root_folder_id ?? "");
    } else if (current.expected_email) {
      setEmail(current.expected_email);
    }
    return current;
  }, []);

  const loadChildren = useCallback(async () => {
    setError("");
    setLoading(true);
    try {
      setListing(await documentsApi.driveTestChildren());
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível listar os itens da pasta.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh().then((current) => {
      if (current.connected) void loadChildren();
    }).catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "Não foi possível consultar o status do Drive."));
  }, [loadChildren, refresh]);

  useEffect(() => {
    if (!attempt || !["authorizing", "verifying", "testing"].includes(attempt.status)) return;
    const timer = window.setTimeout(() => {
      documentsApi.driveTestAttempt(attempt.id).then((next) => {
        setAttempt(next);
        if (next.status === "succeeded") {
          void refresh().then(() => loadChildren());
        }
      }).catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "Não foi possível acompanhar a autorização."));
    }, 2000);
    return () => window.clearTimeout(timer);
  }, [attempt, loadChildren, refresh]);

  async function connect() {
    setError("");
    setListing(null);
    setLoading(true);
    try {
      const result = await documentsApi.connectDriveTest({
        expected_email: email.trim(),
        folder_reference: folder.trim(),
        expected_revision: status.revision,
        confirm_account_scope: confirmedScope,
      });
      setAttempt({ id: result.operation_id, status: result.status, message: "Aguardando a autorização no navegador…", result: null });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível iniciar a conexão.");
    } finally {
      setLoading(false);
    }
  }

  const canConnect = status.ready && status.client_configured && confirmedScope
    && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim()) && folder.trim().length > 0;
  const attemptInProgress = Boolean(attempt && ["authorizing", "verifying", "testing"].includes(attempt.status));

  async function runSyntheticFileTest() {
    setError("");
    setAttempt(null);
    setLoading(true);
    try {
      const result = await documentsApi.driveSyntheticFileTest({
        expected_revision: status.revision,
        confirm_write_scope: confirmedWriteScope,
        confirm_synthetic_file: confirmedSyntheticFile,
      });
      setAttempt({ id: result.operation_id, status: result.status, message: "Aguardando a autorização no navegador…", result: null });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível iniciar a prova sintética.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="drive-page">
      <div className="page-heading">
        <div>
          <p className="eyebrow">CONEXÕES · GOOGLE DRIVE</p>
          <h1>Pasta de teste</h1>
          <p className="heading-subtitle">Valide a conta dedicada e a raiz compartilhada com uma listagem somente leitura.</p>
        </div>
        <span className={`drive-state ${status.connected ? "connected" : "pending"}`}>{status.connected ? "Conectado" : "Configuração pendente"}</span>
      </div>

      <section className="drive-card">
        <div className="section-heading">
          <div><p className="step-label">PREPARAÇÃO</p><h2>Configure a prova de leitura</h2></div>
          <span className="drive-lock" aria-hidden="true">⌑</span>
        </div>
        <ol className="drive-checklist">
          <li className={status.client_configured ? "complete" : ""}><span>1</span><div><strong>Cliente OAuth Desktop</strong><small>{status.client_configured ? "Arquivo local encontrado." : "Baixe o JSON de cliente Desktop do Google Cloud e salve neste Mac."}</small></div></li>
          <li className={status.ready ? "complete" : ""}><span>2</span><div><strong>Banco documental</strong><small>{status.ready ? "Migração de conexão aplicada." : "Feche o app e execute financial-interpreter init-documents."}</small></div></li>
          <li className={status.connected ? "complete" : ""}><span>3</span><div><strong>Conta e pasta dedicadas</strong><small>{status.connected ? `${status.account_email} · ${status.root_name ?? "Pasta de teste"}` : "A pasta de teste precisa estar compartilhada com a conta Google dedicada."}</small></div></li>
        </ol>
        {!status.client_configured && <div className="drive-setup-hint">Configure o caminho em <strong>Configurações → Cliente OAuth Desktop do Drive de teste</strong>. Guarde o JSON apenas neste Mac; o caminho padrão já está ignorado pelo Git.</div>}
        {!status.ready && <div className="drive-setup-hint">{status.message}</div>}

        <form className="drive-connect-form" onSubmit={(event) => { event.preventDefault(); void connect(); }}>
          <label>E-mail exato da conta dedicada
            <input type="email" value={email} maxLength={256} placeholder="drive-teste@exemplo.com" onChange={(event) => setEmail(event.target.value)} autoComplete="off" />
          </label>
          <label>ID ou link da pasta compartilhada
            <input value={folder} maxLength={2048} placeholder="https://drive.google.com/drive/folders/…" onChange={(event) => setFolder(event.target.value)} autoComplete="off" />
          </label>
          <label className="drive-scope-confirm">
            <input type="checkbox" checked={confirmedScope} onChange={(event) => setConfirmedScope(event.target.checked)} />
            <span>Entendo que o Google libera metadados de arquivos em toda a conta dedicada, mas este token não pode ler conteúdo. Nesta prova, o app consulta os metadados dos itens diretamente sob a raiz indicada e não altera ou exclui arquivos.</span>
          </label>
          <div className="drive-form-actions">
            <span>{status.connected ? `Raiz fixa: ${status.root_name ?? "Pasta de teste"}` : "Nenhum arquivo será alterado nesta etapa."}</span>
            <button className="button primary" type="submit" disabled={!canConnect || loading || attemptInProgress}>{loading ? "Iniciando…" : status.connected ? "Verificar novamente" : "Conectar conta de teste"}</button>
          </div>
        </form>
      </section>

      {(attempt || error) && <div className={`alert ${error || attempt?.status === "failed" ? "error" : "success"}`} role={error || attempt?.status === "failed" ? "alert" : "status"}>{error || attempt?.message}</div>}
      {attempt?.status === "succeeded" && attempt.result && <div className="drive-result"><strong>{attempt.result.synthetic_file_name ? "Prova sintética concluída" : "Verificação concluída"}</strong><span>{attempt.result.account_email} · {attempt.result.root_name}</span>{attempt.result.synthetic_file_name ? <small>O app moveu o mesmo PDF por {attempt.result.synthetic_organization_path?.join(" / ")}, conferiu os bytes, restaurou o arquivo à raiz e enviou as pastas e o PDF sintéticos à lixeira. Nenhum documento pessoal foi usado.</small> : <small>{attempt.result.direct_children_checked} item(ns) direto(s) conferidos; nenhum arquivo foi alterado.</small>}</div>}

      {status.connected && <section className="drive-card">
        <div className="section-heading">
          <div><p className="step-label">PRÓXIMA PROVA · ESCRITA REVERSÍVEL</p><h2>Validar criação e limpeza</h2></div>
          <span className={`drive-state ${status.write_test_authorized ? "connected" : "pending"}`}>{status.write_test_authorized ? "Escopo autorizado" : "Ainda não autorizado"}</span>
        </div>
        <p className="heading-subtitle">A organização futura precisa localizar e mover arquivos existentes. Por isso, o Google OAuth solicita acesso de leitura e escrita a todos os arquivos visíveis à conta dedicada; o escopo não é limitado a uma pasta. A conta de teste deve permanecer dedicada ao acervo de teste.</p>
        <form className="drive-connect-form" onSubmit={(event) => { event.preventDefault(); void runSyntheticFileTest(); }}>
          <label className="drive-scope-confirm">
            <input type="checkbox" checked={confirmedWriteScope} onChange={(event) => setConfirmedWriteScope(event.target.checked)} />
            <span>Confirmo que a autorização Drive se aplica à conta Google dedicada inteira e permite ler, criar, editar e excluir arquivos acessíveis por ela.</span>
          </label>
          <label className="drive-scope-confirm">
            <input type="checkbox" checked={confirmedSyntheticFile} onChange={(event) => setConfirmedSyntheticFile(event.target.checked)} />
            <span>Autorizo criar um PDF sintético sem dados pessoais, movê-lo por pastas de teste Contas/Conta/ano/mês, restaurá-lo à raiz e enviar o arquivo e as pastas sintéticas à lixeira (recuperável).</span>
          </label>
          <div className="drive-form-actions">
            <span>{status.write_test_authorized ? "A autorização adicional já está guardada no Keychain deste Mac." : "O Google abrirá o consentimento da conta dedicada."}</span>
            <button className="button primary" type="submit" disabled={!confirmedWriteScope || !confirmedSyntheticFile || loading || attemptInProgress}>{loading ? "Iniciando…" : "Autorizar e testar"}</button>
          </div>
        </form>
      </section>}

      {status.connected && <section className="drive-card drive-listing">
        <div className="section-heading"><div><p className="step-label">RAIZ DE TESTE · SOMENTE METADADOS</p><h2>{listing?.root_name ?? status.root_name ?? "Conteúdo da pasta"}</h2></div><button className="button ghost" type="button" onClick={() => void loadChildren()} disabled={loading}>{loading ? "Lendo…" : "Atualizar lista"}</button></div>
        {loading && !listing ? <p className="muted">Lendo itens diretos da pasta…</p> : listing?.items.length ? <div className="drive-file-list">{listing.items.map((item) => <div className="drive-file" key={item.id}><span className="drive-file-icon">{item.mime_type === "application/vnd.google-apps.folder" ? "DIR" : item.mime_type === "application/pdf" ? "PDF" : "ARQ"}</span><strong title={item.name}>{item.name}</strong><small>{formatSize(item.size_bytes)}</small></div>)}</div> : <p className="empty-inline">A raiz está vazia. A próxima etapa pode validar a escrita com um PDF sintético e reversível.</p>}
        {listing?.next_page_token && <p className="muted">A pasta tem mais itens. Esta tela mostra a primeira página para limitar a leitura de teste.</p>}
      </section>}
    </div>
  );
}
