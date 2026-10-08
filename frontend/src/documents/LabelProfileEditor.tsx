import { useEffect, useMemo, useState } from "react";
import { documentsApi, rulesApi } from "./api";
import type {
  DocumentItem,
  DocumentTarget,
  LabelProfile,
  LabelProfileField,
  LabelProfileSummary,
  LabelProfileTest,
  SourceText,
} from "./types";

const fieldNames: Record<string, string> = {
  "issuer.name": "Nome do emissor",
  "issuer.tax_id": "CNPJ/CPF do emissor",
  "beneficiary.name": "Nome do beneficiário",
  "beneficiary.tax_id": "CNPJ/CPF do beneficiário",
  installation_id: "Instalação / unidade consumidora",
  contract_id: "Contrato",
  customer_id: "Código do cliente",
  "document.reference": "Referência do documento",
};
const fieldKeys = Object.keys(fieldNames);
const blankProfile = (): LabelProfile => ({
  schema_version: 1,
  fields: [{ field_key: "issuer.name", label: "Nome do emissor", capture: "same_line_after_label" }],
});

function stableStringify(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stableStringify).join(",")}]`;
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    return `{${Object.keys(record).sort().map((key) => `${JSON.stringify(key)}:${stableStringify(record[key])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

export default function LabelProfileEditor({ target, onClose }: {
  target: DocumentTarget;
  onClose: () => void;
}) {
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [source, setSource] = useState<SourceText | null>(null);
  const [profile, setProfile] = useState<LabelProfile>(blankProfile);
  const [summary, setSummary] = useState<LabelProfileSummary | null>(null);
  const [test, setTest] = useState<LabelProfileTest | null>(null);
  const [loading, setLoading] = useState(true);
  const [reading, setReading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    setMessage("");
    setSummary(null);
    setTest(null);
    setSource(null);
    setSelectedId("");
    Promise.all([rulesApi.labelProfile(target.id), documentsApi.list(100, 0)])
      .then(([loadedProfile, page]) => {
        if (cancelled) return;
        setSummary(loadedProfile);
        setProfile(loadedProfile.draft ?? blankProfile());
        setDocuments(page.items);
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : "Não foi possível carregar o perfil de leitura.");
      })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [target.id]);

  useEffect(() => {
    let cancelled = false;
    setSource(null);
    if (!selectedId) return () => { cancelled = true; };
    setReading(true);
    setError("");
    documentsApi.sourceText(selectedId)
      .then((result) => { if (!cancelled) setSource(result); })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : "Não foi possível ler o texto local do documento.");
      })
      .finally(() => { if (!cancelled) setReading(false); });
    return () => { cancelled = true; };
  }, [selectedId]);

  const isDirty = useMemo(
    () => stableStringify(profile) !== stableStringify(summary?.draft ?? null),
    [profile, summary],
  );
  const usedKeys = new Set(profile.fields.map((field) => field.field_key));
  const textDocuments = documents.filter((document) =>
    ["application/pdf", "image/png", "image/jpeg"].includes(document.mime_type),
  );

  function updateField(index: number, changes: Partial<LabelProfileField>) {
    setProfile((current) => ({
      ...current,
      fields: current.fields.map((field, fieldIndex) => fieldIndex === index ? { ...field, ...changes } : field),
    }));
    setTest(null);
    setMessage("");
  }

  function updateProfile(next: LabelProfile) {
    setProfile(next);
    setTest(null);
    setMessage("");
  }

  async function saveDraft() {
    if (!summary) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const saved = await rulesApi.saveLabelProfile(target.id, summary.revision, profile);
      setSummary(saved);
      setProfile(saved.draft ?? profile);
      setTest(null);
      setMessage("Rascunho salvo. Agora teste-o com o documento escolhido.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível salvar o perfil.");
    } finally {
      setBusy(false);
    }
  }

  async function runTest() {
    if (!summary?.draft_hash || !selectedId) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const result = await rulesApi.testLabelProfile(target.id, summary.revision, summary.draft_hash, selectedId);
      setTest(result);
      setMessage(result.passed
        ? "Todos os campos foram encontrados sem ambiguidade neste exemplo."
        : "Revise os rótulos: há campos ausentes ou com mais de um valor possível.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível testar o perfil.");
    } finally {
      setBusy(false);
    }
  }

  async function publish() {
    if (!summary || !test?.passed) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const saved = await rulesApi.publishLabelProfile(target.id, summary.revision, test.id);
      setSummary(saved);
      setTest(null);
      setMessage(`Perfil publicado como versão ${saved.current_version} e ativado para sugestões locais.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível publicar o perfil.");
    } finally {
      setBusy(false);
    }
  }

  async function toggleEnabled() {
    if (!summary) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const saved = await rulesApi.setLabelProfileEnabled(target.id, summary.revision, !summary.enabled);
      setSummary(saved);
      setTest(null);
      setMessage(saved.enabled ? "Perfil ativado para novas sugestões locais." : "Perfil desativado; versões publicadas foram preservadas.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível alterar a ativação do perfil.");
    } finally {
      setBusy(false);
    }
  }

  const canAddField = profile.fields.length < 10 && fieldKeys.some((key) => !usedKeys.has(key));

  return (
    <section className="label-profile-editor" aria-labelledby={`label-profile-title-${target.id}`}>
      <div className="label-profile-heading">
        <div><p className="step-label">LEITURA LOCAL POR RÓTULOS</p><h3 id={`label-profile-title-${target.id}`}>Ensinar o leitor · {target.name}</h3><p>Use um exemplo desta conta para mapear rótulos impressos nos documentos para campos que as regras podem reconhecer.</p></div>
        <button className="button secondary" type="button" onClick={onClose}>Fechar</button>
      </div>
      {(error || message) && <div className={`alert ${error ? "error" : "success"}`} role={error ? "alert" : "status"}>{error || message}</div>}
      {loading ? <div className="empty-queue">Carregando perfil e documentos locais…</div> : <>
        <label className="rule-select">Documento de exemplo
          <select value={selectedId} onChange={(event) => { setSelectedId(event.target.value); setTest(null); setError(""); }}>
            <option value="">Escolha uma fatura ou comprovante já recebido</option>
            {textDocuments.map((document) => <option value={document.id} key={document.id}>{document.name} · {document.classification.document_type}</option>)}
          </select>
        </label>
        {!textDocuments.length && <div className="empty-queue"><div><strong>Envie uma fatura ou comprovante para usar como exemplo</strong><small>Escolha um PDF ou foto legível recebido na tela Documentos. NF-e XML já é lida pelo extrator estruturado e não precisa de perfil por rótulos.</small></div></div>}
        {reading && <p className="rule-help">Lendo o arquivo localmente…</p>}
        {source && <div className="label-source-preview"><div><strong>Texto reconhecido no dispositivo</strong><small>Prévia limitada a 12.000 caracteres. O texto completo não fica guardado no banco de dados.</small></div><pre>{source.text.slice(0, 12_000)}{source.text.length > 12_000 ? "\n… prévia cortada …" : ""}</pre></div>}
        {selectedId && !reading && !source && !error && <p className="rule-warning">O arquivo não tem texto legível pelo extrator local atual. PDF com texto embutido e OCR macOS podem ser usados como exemplos.</p>}

        <div className="label-fields-heading"><div><h4>Rótulos que identificam esta conta</h4><p>Escreva o rótulo como aparece no documento. O leitor local compara sem diferenciar maiúsculas ou acentos.</p></div><button className="button secondary" type="button" disabled={!canAddField} onClick={() => {
          const fieldKey = fieldKeys.find((key) => !usedKeys.has(key));
          if (fieldKey) updateProfile({ ...profile, fields: [...profile.fields, { field_key: fieldKey, label: "", capture: "same_line_after_label" }] });
        }}>＋ Campo</button></div>
        <div className="label-profile-fields">{profile.fields.map((field, index) => <div className="label-profile-field" key={`${field.field_key}-${index}`}>
          <label>Campo normalizado<select value={field.field_key} onChange={(event) => updateField(index, { field_key: event.target.value })}>{fieldKeys.map((key) => <option value={key} key={key} disabled={key !== field.field_key && usedKeys.has(key)}>{fieldNames[key]}</option>)}</select></label>
          <label>Rótulo literal<input value={field.label} maxLength={80} onChange={(event) => updateField(index, { label: event.target.value })} placeholder="Ex.: Unidade consumidora" /></label>
          <label>Onde está o valor<select value={field.capture} onChange={(event) => updateField(index, { capture: event.target.value as LabelProfileField["capture"] })}><option value="same_line_after_label">Depois do rótulo na mesma linha</option><option value="next_nonempty_line">Na próxima linha preenchida</option></select></label>
          {profile.fields.length > 1 && <button className="button secondary label-remove-field" type="button" onClick={() => updateProfile({ ...profile, fields: profile.fields.filter((_, fieldIndex) => fieldIndex !== index) })}>Remover</button>}
        </div>)}</div>

        {test && <div className={`label-profile-test ${test.passed ? "passed" : "failed"}`}><strong>{test.passed ? "Leitura aprovada para este exemplo" : "Leitura precisa de ajuste"}</strong>{test.diagnostics.map((item) => {
          const field = test.fields.find((candidate) => candidate.field_key === item.field_key);
          const status = item.status === "found" ? "Encontrado" : item.status === "ambiguous" ? "Ambíguo · valores diferentes" : item.status === "too_many_matches" ? "Muitos rótulos · refine o perfil" : "Não encontrado";
          return <div className="label-profile-result" key={item.field_key}><span>{fieldNames[item.field_key] ?? item.field_key}</span><strong>{field?.normalized_value ?? status}</strong>{field && <small>{field.evidence}</small>}</div>;
        })}</div>}
        {summary?.current_version ? <div className="destination-preview label-profile-version"><span>PERFIL PUBLICADO</span><strong>Versão {summary.current_version} · {summary.enabled ? "ativo para sugestões locais" : "desativado"}</strong><small>Alterar o rascunho não muda a versão publicada até testar e publicar novamente.</small></div> : <p className="rule-help">O perfil publicado só complementa as evidências usadas nas sugestões; a classificação continua exigindo sua confirmação.</p>}
        <div className="label-profile-actions">
          <button className="button secondary" type="button" disabled={busy || !isDirty} onClick={() => void saveDraft()}>{busy ? "Salvando…" : "Salvar rascunho"}</button>
          <button className="button secondary" type="button" disabled={busy || isDirty || !summary?.draft_hash || !selectedId || !source} onClick={() => void runTest()}>{busy ? "Testando…" : "Testar com este exemplo"}</button>
          {summary?.current_version ? <button className="button secondary" type="button" disabled={busy} onClick={() => void toggleEnabled()}>{summary.enabled ? "Desativar perfil" : "Ativar perfil"}</button> : null}
          <button className="save-button" type="button" disabled={busy || isDirty || !test?.passed || !summary?.draft_hash || test.profile_hash !== summary.draft_hash} onClick={() => void publish()}>{busy ? "Publicando…" : summary?.current_version ? `Publicar versão ${summary.current_version + 1}` : "Publicar perfil testado"}</button>
        </div>
      </>}
    </section>
  );
}
