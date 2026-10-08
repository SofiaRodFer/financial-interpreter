import { useCallback, useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";
import { documentsApi } from "./api";
import type { DocumentCategory, DocumentTarget } from "./types";
import LabelProfileEditor from "./LabelProfileEditor";

type TargetKind = "account" | "subject";
type TargetDraft = {
  id?: string;
  revision?: number;
  name: string;
  category: DocumentCategory;
  folder_label: string;
  active: boolean;
};

const blankDraft = (kind: TargetKind): TargetDraft => ({
  name: "",
  category: kind === "account" ? "Contas" : "Notas fiscais",
  folder_label: "",
  active: true,
});

export default function TargetsPage({ kind, labelProfilesEnabled = true }: { kind: TargetKind; labelProfilesEnabled?: boolean }) {
  const [items, setItems] = useState<DocumentTarget[]>([]);
  const [ready, setReady] = useState<boolean | null>(null);
  const [draft, setDraft] = useState<TargetDraft | null>(null);
  const [allowShared, setAllowShared] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [profileTargetId, setProfileTargetId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const status = await documentsApi.configurationStatus();
      setReady(status.ready);
      if (!status.ready) {
        setItems([]);
        return;
      }
      setItems(kind === "account" ? await documentsApi.accounts() : await documentsApi.subjects());
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível carregar os cadastros.");
    } finally {
      setLoading(false);
    }
  }, [kind]);

  useEffect(() => {
    setDraft(null);
    setMessage("");
    void load();
  }, [load]);

  const duplicateDestination = useMemo(() => {
    if (!draft?.folder_label.trim()) return false;
    return items.some((item) => item.id !== draft.id && item.category === draft.category &&
      item.folder_label.toLocaleLowerCase() === draft.folder_label.trim().toLocaleLowerCase());
  }, [draft, items]);

  function edit(item: DocumentTarget) {
    setProfileTargetId(null);
    setError("");
    setMessage("");
    setAllowShared(false);
    setDraft({
      id: item.id,
      revision: item.revision,
      name: item.name,
      category: item.category,
      folder_label: item.folder_label,
      active: item.active,
    });
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!draft) return;
    setSaving(true);
    setError("");
    setMessage("");
    try {
      const payload = {
        name: draft.name,
        category: draft.category,
        folder_label: draft.folder_label,
        allow_shared_destination: allowShared,
      };
      const saved = draft.id && draft.revision
        ? await documentsApi.updateTarget(kind, draft.id, {
            ...payload,
            active: draft.active,
            expected_revision: draft.revision,
          })
        : await documentsApi.createTarget(kind, payload);
      setItems((current) => {
        const others = current.filter((item) => item.id !== saved.id);
        return [...others, saved].sort((a, b) => Number(b.active) - Number(a.active) || a.name.localeCompare(b.name, "pt-BR"));
      });
      setDraft(null);
      setProfileTargetId(null);
      setAllowShared(false);
      setMessage("Cadastro salvo. A nova versão do destino não move arquivos antigos.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível salvar o cadastro.");
    } finally {
      setSaving(false);
    }
  }

  const heading = kind === "account" ? "Contas recorrentes" : "Assuntos avulsos";
  const categoryOptions: DocumentCategory[] = kind === "account" ? ["Contas"] : ["Notas fiscais", "Outros"];

  if (ready === false) {
    return (
      <section className="target-page">
        <p className="eyebrow">DOCUMENTOS · CONFIGURAÇÃO</p>
        <h1>{heading}</h1>
        <div className="setup-card target-setup-card">
          <h2>Atualize o cadastro local</h2>
          <p>Este espaço usa uma migração aditiva. Feche o app e execute o comando abaixo para ativar contas, destinos lógicos e regras.</p>
          <code>financial-interpreter init-documents</code>
          <p className="muted">A migração cria um backup antes de alterar o banco. Nenhuma pasta do Drive será criada.</p>
          <button className="button secondary" type="button" onClick={() => void load()}>Verificar novamente</button>
        </div>
      </section>
    );
  }

  return (
    <section className="target-page">
      <div className="page-heading">
        <div>
          <p className="eyebrow">DOCUMENTOS · CONFIGURAÇÃO</p>
          <h1>{heading}</h1>
          <p className="heading-subtitle">
            {kind === "account"
              ? "Associe cada conta recorrente ao nome da pasta que usará quando o Drive for conectado."
              : "Organize notas e outros documentos por assunto, sem criar contas recorrentes fictícias."}
          </p>
        </div>
        <button className="save-button target-new-button" type="button" onClick={() => { setDraft(blankDraft(kind)); setAllowShared(false); setError(""); setMessage(""); }}>
          ＋ Novo cadastro
        </button>
      </div>

      <div className="target-notice">
        <strong>Destino lógico</strong>
        <span>O app mostra e versiona o caminho planejado. O Drive ainda não está conectado, então esta tela não cria nem move pastas ou arquivos.</span>
      </div>

      {(message || error) && <div className={`alert ${error ? "error" : "success"}`} role={error ? "alert" : "status"}>{error || message}</div>}

      {draft && (
        <form className="target-form" onSubmit={(event) => void save(event)}>
          <div className="section-heading"><div><p className="step-label">CADASTRO LOCAL</p><h2>{draft.id ? "Editar destino" : "Adicionar destino"}</h2></div></div>
          <div className="target-fields">
            <label>Nome que você usa
              <input autoFocus required maxLength={120} value={draft.name} placeholder={kind === "account" ? "Ex.: Energia · Apartamento" : "Ex.: Equipamentos de cozinha"} onChange={(event) => setDraft({ ...draft, name: event.target.value })} />
            </label>
            {kind === "subject" && <label>Categoria
              <select value={draft.category} onChange={(event) => setDraft({ ...draft, category: event.target.value as DocumentCategory })}>
                {categoryOptions.map((category) => <option value={category} key={category}>{category}</option>)}
              </select>
            </label>}
            <label className="target-folder-field">Nome da pasta-base
              <input required maxLength={120} value={draft.folder_label} placeholder={kind === "account" ? "Ex.: Enel Apartamento" : "Ex.: Compras e garantias"} onChange={(event) => { setDraft({ ...draft, folder_label: event.target.value }); setAllowShared(false); }} />
              <small>Informe apenas o nome de uma pasta, sem caminho. A estrutura planejada termina em ano/mês.</small>
            </label>
          </div>
          {draft.id && <label className="target-active"><input type="checkbox" checked={draft.active} onChange={(event) => setDraft({ ...draft, active: event.target.checked })} /> Cadastro ativo para novas classificações</label>}
          {duplicateDestination && (
            <label className="shared-destination-confirm"><input type="checkbox" checked={allowShared} onChange={(event) => setAllowShared(event.target.checked)} /> Confirmo que este cadastro deve compartilhar a mesma pasta-base com outro destino da categoria.</label>
          )}
          <div className="destination-preview target-preview">
            <span>PRÉVIA DO DESTINO LÓGICO</span>
            <strong>Documentos / {draft.category} / {draft.folder_label || "Pasta-base"} / AAAA / MM</strong>
            <small>{kind === "account" ? "A competência lida e confirmada na fatura determina o ano/mês." : "O período vem da data de emissão lida ou de uma correção sua."}</small>
          </div>
          <div className="form-actions target-form-actions">
            <button className="button secondary" type="button" onClick={() => setDraft(null)}>Cancelar</button>
            <button className="save-button" type="submit" disabled={saving || (duplicateDestination && !allowShared)}>{saving ? "Salvando…" : "Salvar destino"}</button>
          </div>
        </form>
      )}

      <div className="target-list-heading"><h2>Destinos cadastrados</h2><span>{items.length}</span></div>
      {loading ? <div className="empty-queue">Carregando cadastros…</div> : items.length ? (
        <div className="target-list">
          {items.map((item) => (
            <div className="target-entry" key={item.id}>
              <article className={`target-card ${item.active ? "" : "inactive"}`}>
                <div className="target-card-main">
                  <span className="target-icon" aria-hidden="true">{kind === "account" ? "◷" : "▤"}</span>
                  <div><strong>{item.name}</strong><small>{item.category} · pasta-base “{item.folder_label}” · destino v{item.destination_version}</small></div>
                </div>
                <code>{item.destination_sample.join(" / ")}</code>
                <span className={`target-active-pill ${item.active ? "" : "off"}`}>{item.active ? "Ativo" : "Inativo"}</span>
                <div className="target-card-actions">
                  {item.active && labelProfilesEnabled && <button className="button secondary" type="button" aria-expanded={profileTargetId === item.id} onClick={() => setProfileTargetId((current) => current === item.id ? null : item.id)}>Configurar leitura</button>}
                  <button className="button secondary" type="button" onClick={() => edit(item)}>Editar</button>
                </div>
              </article>
              {profileTargetId === item.id && item.active && <LabelProfileEditor target={item} onClose={() => setProfileTargetId(null)} />}
            </div>
          ))}
        </div>
      ) : (
        <div className="empty-queue"><span aria-hidden="true">＋</span><div><strong>Nenhum destino cadastrado</strong><small>Adicione a primeira conta ou assunto para preparar sua organização por ano/mês.</small></div></div>
      )}
    </section>
  );
}
