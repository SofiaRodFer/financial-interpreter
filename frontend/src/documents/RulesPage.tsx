import { useCallback, useEffect, useMemo, useState } from "react";
import type { DocumentRule, DocumentTarget, DocumentType, DocumentItem, ExtractedField, RuleSummary, RuleTestResult } from "./types";
import { documentsApi, rulesApi } from "./api";

const steps = ["Exemplo e destino", "Leitura", "Identificadores", "Condições", "Destino e período", "Testar", "Publicar"];
const fieldNames: Record<string, string> = {
  "issuer.name": "Nome do emissor/beneficiário",
  "issuer.tax_id": "CNPJ/CPF do emissor",
  "beneficiary.name": "Nome do beneficiário",
  "beneficiary.tax_id": "CNPJ/CPF do beneficiário",
  installation_id: "Instalação / unidade consumidora",
  contract_id: "Contrato",
  customer_id: "Código do cliente",
  "document.reference": "Referência do documento",
  "fiscal.access_key": "Chave de acesso fiscal",
  competence: "Competência",
  organization_period: "Mês de emissão",
  issued_on: "Data de emissão",
  due_on: "Vencimento",
  payment_date: "Data de pagamento",
  amount: "Valor",
};
const stableFields = new Set(["issuer.name", "issuer.tax_id", "beneficiary.name", "beneficiary.tax_id", "installation_id", "contract_id", "customer_id", "document.reference", "fiscal.access_key"]);
const allowedDocumentTypes = new Set<DocumentType>(["bill", "payment_receipt", "bank_slip", "nfe", "nfce", "nfse", "receipt", "other"]);

function stableStringify(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stableStringify).join(",")}]`;
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    return `{${Object.keys(record).sort().map((key) => `${JSON.stringify(key)}:${stableStringify(record[key])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

function stateLabel(state: string): string {
  if (state === "true") return "Corresponde";
  if (state === "false") return "Não corresponde";
  return "Campo ausente";
}

function fieldMap(fields: ExtractedField[] | undefined): Record<string, ExtractedField> {
  const result: Record<string, ExtractedField> = {};
  for (const field of fields ?? []) result[field.field_key] ??= field;
  return result;
}

export default function RulesPage({ onOpenTargets, ruleExecutionEnabled = true, labelProfilesEnabled = true }: { onOpenTargets: (kind: "accounts" | "subjects") => void; ruleExecutionEnabled?: boolean; labelProfilesEnabled?: boolean }) {
  const [ready, setReady] = useState<boolean | null>(null);
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [targets, setTargets] = useState<DocumentTarget[]>([]);
  const [rules, setRules] = useState<RuleSummary[]>([]);
  const [step, setStep] = useState(0);
  const [exampleId, setExampleId] = useState("");
  const [example, setExample] = useState<DocumentItem | null>(null);
  const [labelProfileFields, setLabelProfileFields] = useState<ExtractedField[]>([]);
  const [labelProfileDiagnostics, setLabelProfileDiagnostics] = useState<{ field_key: string; status: string }[]>([]);
  const [labelProfileVersion, setLabelProfileVersion] = useState(0);
  const [loadingLabelProfile, setLoadingLabelProfile] = useState(false);
  const [loadingExample, setLoadingExample] = useState(false);
  const [name, setName] = useState("");
  const [groups, setGroups] = useState<string[][]>([[]]);
  const [operators, setOperators] = useState<Record<string, "eq" | "in" | "contains" | "exists">>({});
  const [expectedValues, setExpectedValues] = useState<Record<string, string>>({});
  const [targetId, setTargetId] = useState("");
  const [periodField, setPeriodField] = useState<"competence" | "organization_period" | "issued_on">("competence");
  const [negativeId, setNegativeId] = useState("");
  const [savedRule, setSavedRule] = useState<RuleSummary | null>(null);
  const [testResult, setTestResult] = useState<RuleTestResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const configuration = await documentsApi.configurationStatus();
      setReady(configuration.ready);
      if (!configuration.ready) return;
      const [page, accounts, subjects, savedRules] = await Promise.all([
        documentsApi.list(100, 0), documentsApi.accounts(), documentsApi.subjects(), rulesApi.list(),
      ]);
      setDocs(page.items);
      setTargets([...accounts, ...subjects]);
      setRules(savedRules);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível abrir as regras.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const sourceCandidates = useMemo(() => fieldMap(example?.extracted_fields), [example]);
  const labelProfileConflicts = useMemo(() => new Set(labelProfileFields
    .filter((field) => sourceCandidates[field.field_key] && sourceCandidates[field.field_key].normalized_value !== field.normalized_value)
    .map((field) => field.field_key)), [labelProfileFields, sourceCandidates]);
  const candidates = useMemo(() => {
    const combined = { ...sourceCandidates };
    for (const field of labelProfileFields) {
      if (!combined[field.field_key]) combined[field.field_key] = field;
    }
    for (const key of labelProfileConflicts) delete combined[key];
    return combined;
  }, [sourceCandidates, labelProfileFields, labelProfileConflicts]);
  const docType = candidates.document_type?.normalized_value as DocumentType | undefined;
  const validDocType = docType && allowedDocumentTypes.has(docType);
  const target = targets.find((item) => item.id === targetId);
  const availableFields = Object.keys(candidates).filter((key) => key in fieldNames && !labelProfileConflicts.has(key));
  const rule = useMemo<DocumentRule | null>(() => {
    if (!exampleId || !validDocType || !target || !name.trim() || groups.some((group) => group.length === 0)) return null;
    const anyOf = groups.map((keys, groupIndex) => ({
      all_of: keys.map((key) => {
        const op = operators[`${groupIndex}:${key}`] ?? "eq";
        if (op === "exists") return { field: key, op } as const;
        if (op === "in") return {
          field: key,
          op,
          values: (expectedValues[key] ?? candidates[key]?.normalized_value ?? "")
            .split(";").map((value) => value.trim()).filter(Boolean),
        } as const;
        return { field: key, op, value: expectedValues[key] ?? candidates[key]?.normalized_value ?? "" } as const;
      }),
    }));
    return {
      schema_version: 1,
      name: name.trim(),
      document_types: [docType as DocumentType],
      any_of: anyOf,
      actions: target.kind === "account"
        ? { account_id: target.id, document_category: "Contas" }
        : { subject_id: target.id, document_category: target.category },
      period_strategy: { kind: "explicit_field", field: target.kind === "account" ? "competence" : periodField },
      automatic_archive: false,
      example_document_ids: [exampleId],
    };
  }, [exampleId, validDocType, target, name, groups, operators, expectedValues, candidates, docType, periodField]);
  const isDirty = Boolean(rule && savedRule?.draft && stableStringify(rule) !== stableStringify(savedRule.draft));
  const variableCondition = groups.some((group) => group.some((key) => !stableFields.has(key)));

  async function selectExample(id: string) {
    setExampleId(id);
    setExample(null);
    setSavedRule(null);
    setTestResult(null);
    setTargetId("");
    setLabelProfileFields([]);
    setLabelProfileDiagnostics([]);
    setLabelProfileVersion(0);
    setGroups([[]]);
    setOperators({});
    setExpectedValues({});
    setName("");
    setLoadingExample(true);
    setError("");
    if (!id) {
      setLoadingExample(false);
      return;
    }
    try {
      const item = await documentsApi.get(id);
      setExample(item);
      setName(item.name.replace(/\.[^.]+$/, ""));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível ler o exemplo.");
    } finally {
      setLoadingExample(false);
    }
  }

  function updateGroups(next: string[][]) {
    setGroups(next);
    setTestResult(null);
  }

  async function selectTarget(id: string) {
    const selected = targets.find((item) => item.id === id);
    setTargetId(id);
    setLabelProfileFields([]);
    setLabelProfileDiagnostics([]);
    setLabelProfileVersion(0);
    setTestResult(null);
    if (selected?.kind === "account") setPeriodField("competence");
    else if (selected?.kind === "subject") setPeriodField("organization_period");
    if (!selected || !exampleId) return;
    if (!labelProfilesEnabled) {
      setMessage("Este backend salva rascunhos; leitura complementar por rótulos ainda não está conectada.");
      return;
    }
    setLoadingLabelProfile(true);
    setError("");
    try {
      const result = await rulesApi.labelProfileFields(exampleId, id);
      setLabelProfileFields(result.fields);
      setLabelProfileDiagnostics(result.diagnostics);
      setLabelProfileVersion(result.version);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível aplicar o perfil local desta conta.");
    } finally {
      setLoadingLabelProfile(false);
    }
  }

  function toggleField(groupIndex: number, key: string) {
    const next = groups.map((group) => [...group]);
    next[groupIndex] = next[groupIndex].includes(key)
      ? next[groupIndex].filter((item) => item !== key)
      : [...next[groupIndex], key];
    updateGroups(next);
    setExpectedValues((current) => ({ ...current, [key]: current[key] ?? candidates[key]?.normalized_value ?? "" }));
  }

  function buildRule(): DocumentRule {
    if (!rule) throw new Error("Complete o nome, os identificadores e o destino antes de salvar.");
    if (!example || !validDocType) throw new Error("O tipo documental ainda não foi reconhecido no exemplo.");
    return rule;
  }

  async function saveDraft(): Promise<RuleSummary> {
    const payload = buildRule();
    const saved = savedRule
      ? await rulesApi.update(savedRule.id, savedRule.revision, payload)
      : await rulesApi.create(payload);
    setSavedRule(saved);
    setRules((current) => [saved, ...current.filter((item) => item.id !== saved.id)]);
    setTestResult(null);
    return saved;
  }

  async function runTest() {
    if (!ruleExecutionEnabled) return;
    if (!negativeId) {
      setError("Escolha um exemplo negativo para confirmar o que esta regra deve rejeitar.");
      return;
    }
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const saved = await saveDraft();
      if (!saved.draft_hash) throw new Error("O rascunho não retornou uma impressão digital válida.");
      const result = await rulesApi.test(saved.id, {
        expected_revision: saved.revision,
        draft_hash: saved.draft_hash,
        positive_document_ids: [exampleId],
        negative_document_ids: [negativeId],
      });
      setTestResult(result);
      setStep(5);
      setMessage(result.can_publish ? "O teste positivo e o negativo passaram." : "O teste encontrou diferenças para revisar.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível testar esta regra.");
    } finally {
      setBusy(false);
    }
  }

  async function publish() {
    if (!ruleExecutionEnabled) return;
    if (!savedRule || !testResult?.can_publish || isDirty) return;
    setBusy(true);
    setError("");
    try {
      const published = await rulesApi.publish(savedRule.id, savedRule.revision, testResult.id);
      setSavedRule(published);
      setRules((current) => [published, ...current.filter((item) => item.id !== published.id)]);
      setMessage(`Regra publicada como versão ${published.current_version}. Ela pode sugerir classificações locais; arquivamento automático permanece desligado.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível publicar esta regra.");
    } finally {
      setBusy(false);
    }
  }

  async function editRule(item: RuleSummary) {
    const source = item.draft ?? item.published;
    const sourceId = source?.example_document_ids[0];
    if (!source || !sourceId) {
      setError("Esta regra não tem um exemplo local para abrir no assistente.");
      return;
    }
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const document = await documentsApi.get(sourceId);
      setExampleId(sourceId);
      setExample(document);
      setName(source.name);
      setGroups(source.any_of.map((group) => group.all_of.map((condition) => condition.field)));
      const nextOperators: Record<string, "eq" | "in" | "contains" | "exists"> = {};
      const nextValues: Record<string, string> = {};
      source.any_of.forEach((group, groupIndex) => group.all_of.forEach((condition) => {
        nextOperators[`${groupIndex}:${condition.field}`] = condition.op;
        if (condition.value !== undefined) nextValues[condition.field] = condition.value;
        else if (condition.values) nextValues[condition.field] = condition.values.join("; ");
      }));
      setOperators(nextOperators);
      setExpectedValues(nextValues);
      const sourceTargetId = source.actions.account_id ?? source.actions.subject_id ?? "";
      setTargetId(sourceTargetId);
      if (sourceTargetId) {
        try {
          const profileFields = await rulesApi.labelProfileFields(sourceId, sourceTargetId);
          setLabelProfileFields(profileFields.fields);
          setLabelProfileDiagnostics(profileFields.diagnostics);
          setLabelProfileVersion(profileFields.version);
        } catch {
          setLabelProfileFields([]);
          setLabelProfileDiagnostics([]);
          setLabelProfileVersion(0);
        }
      }
      setPeriodField(source.period_strategy.field);
      setNegativeId("");
      setSavedRule(item);
      setTestResult(null);
      setStep(0);
      setMessage(`Rascunho de “${item.name}” aberto. Alterações exigem novo teste antes de publicar.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível abrir esta regra.");
    } finally {
      setBusy(false);
    }
  }

  async function toggleRule(item: RuleSummary) {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const updated = await rulesApi.setEnabled(item.id, item.revision, !item.enabled);
      setRules((current) => current.map((ruleItem) => ruleItem.id === updated.id ? updated : ruleItem));
      if (savedRule?.id === updated.id) setSavedRule(updated);
      setMessage(updated.enabled ? "Regra ativada para sugestões locais." : "Regra desativada; versões publicadas foram preservadas.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível alterar o estado da regra.");
    } finally {
      setBusy(false);
    }
  }

  if (ready === false) {
    return <section className="rules-page"><p className="eyebrow">DOCUMENTOS · CONFIGURAÇÃO</p><h1>Regras por exemplo</h1><div className="setup-card target-setup-card"><h2>Atualize o cadastro local</h2><p>Feche o app e execute o comando abaixo para ativar regras testáveis e versões imutáveis.</p><code>financial-interpreter init-documents</code><button className="button secondary" type="button" onClick={() => void load()}>Verificar novamente</button></div></section>;
  }

  const stepNextEnabled = [
    Boolean(exampleId && example && validDocType && target && !loadingLabelProfile),
    Boolean(example && availableFields.length),
    Boolean(groups[0]?.length),
    groups.every((group) => group.length > 0),
    Boolean(rule),
    Boolean(testResult?.can_publish),
    Boolean(testResult?.can_publish),
  ];

  return (
    <section className="rules-page">
      <div className="page-heading rules-heading">
        <div><p className="eyebrow">DOCUMENTOS · CONFIGURAÇÃO</p><h1>Regras por exemplo</h1><p className="heading-subtitle">Escolha um documento, selecione os dados que identificam a conta ou assunto e teste antes de publicar.</p></div>
        <span className="local-mark"><i /> {ruleExecutionEnabled ? "Sem conexão com o Drive" : "Somente rascunhos hospedados"}</span>
      </div>
      {!ruleExecutionEnabled && <div className="target-notice"><strong>Teste e publicação ainda indisponíveis</strong><span>Você pode cadastrar e editar rascunhos por owner. A composição hospedada de extrações e documentos ainda precisa ser conectada para testar, publicar ou ativar regras.</span></div>}
      {(error || message) && <div className={`alert ${error ? "error" : "success"}`} role={error ? "alert" : "status"}>{error || message}</div>}

      <div className="rule-wizard">
        <nav className="rule-steps" aria-label="Etapas da regra">
          {steps.map((label, index) => <button aria-label={`Etapa ${index + 1}: ${label}`} className={step === index ? "current" : index < step ? "completed" : ""} type="button" key={label} onClick={() => index <= step && setStep(index)}><b>{index + 1}</b><span>{label}</span></button>)}
        </nav>

        <div className="rule-stage">
          {step === 0 && <>
            <p className="step-label">ETAPA 1 · EXEMPLO E DESTINO</p><h2>Escolha o documento e a conta que ele deve reconhecer</h2><p className="rule-help">A regra usa os campos de extração registrados para o documento. Salvar mantém apenas o rascunho e não move arquivos.</p>
            {loading ? <div className="empty-queue">Carregando documentos…</div> : <label className="rule-select">Documento de exemplo
              <select value={exampleId} onChange={(event) => void selectExample(event.target.value)}><option value="">Selecione um documento</option>{docs.map((item) => <option value={item.id} key={item.id}>{item.name} · {item.classification.document_type}</option>)}</select>
            </label>}
            {loadingExample && <p className="rule-help">Lendo evidências extraídas localmente…</p>}
            <label className="rule-select">Conta recorrente ou assunto
              <select value={targetId} disabled={!example} onChange={(event) => void selectTarget(event.target.value)}><option value="">Selecione o destino</option>{targets.filter((item) => item.active).map((item) => <option value={item.id} key={item.id}>{item.name} · {item.category} · {item.folder_label}</option>)}</select>
            </label>
            {loadingLabelProfile && <p className="rule-help">Lendo o perfil desta conta no documento…</p>}
            {!targets.some((item) => item.active) && <div className="empty-queue"><div><strong>Cadastre uma conta ou assunto primeiro</strong><small>O assistente usa destinos configurados, não caminhos digitados livremente.</small></div><button className="button secondary" type="button" onClick={() => onOpenTargets("accounts")}>Abrir contas</button></div>}
            {target && <div className="destination-preview"><span>DESTINO LÓGICO</span><strong>Documentos / {target.category} / {target.folder_label} / {target.kind === "account" ? "AAAA / MM pela competência" : "AAAA / MM pela emissão"}</strong><small>{labelProfileVersion ? `Perfil de leitura v${labelProfileVersion} incluído.` : "Sem perfil de rótulos publicado; serão usados os campos gerais disponíveis."} A seleção ainda não cria pasta nem move arquivos.</small></div>}
            {!validDocType && example && <p className="rule-warning">O tipo documental ainda não foi reconhecido no exemplo. Escolha outro arquivo com um tipo lido localmente.</p>}
          </>}

          {step === 1 && <>
            <p className="step-label">ETAPA 2 · LEITURA</p><h2>Confira o que foi extraído</h2><p className="rule-help">A regra usa os campos desta leitura. Uma correção manual de classificação não altera nem ensina o extrator.</p>
            {example?.extracted_fields?.length || labelProfileFields.length ? <div className="rule-evidence-list">{[...(example?.extracted_fields ?? []), ...labelProfileFields.filter((field) => !sourceCandidates[field.field_key])].map((field, index) => <div className="rule-evidence" key={`${field.field_key}-${index}`}><span>{fieldNames[field.field_key] ?? field.field_key}</span><strong>{field.normalized_value || "Não identificado"}</strong><small>{field.evidence} · {field.method} · {field.quality}</small></div>)}</div> : <div className="empty-queue"><div><strong>Não encontrei campos utilizáveis</strong><small>Este documento pode continuar classificado manualmente, mas ainda não fornece um exemplo de regra.</small></div></div>}
            {loadingLabelProfile && <p className="rule-help">Aplicando o perfil local desta conta ao exemplo…</p>}
            {labelProfileVersion > 0 && <p className="rule-help">Campos complementares vêm do perfil publicado v{labelProfileVersion} desta conta.</p>}
            {labelProfileDiagnostics.some((item) => item.status === "ambiguous" || item.status === "too_many_matches") && <p className="rule-warning">O perfil encontrou rótulos ambíguos ou repetidos demais neste documento. Esses campos não podem identificar esta regra até que você ajuste o perfil.</p>}
            {labelProfileConflicts.size > 0 && <p className="rule-warning">O leitor geral e o perfil por rótulo discordam em {Array.from(labelProfileConflicts).map((key) => fieldNames[key] ?? key).join(", ")}. Esses campos foram retirados dos determinadores até você revisar o perfil.</p>}
            {example?.classification.confirmed && <p className="rule-warning">A classificação desse documento foi confirmada manualmente. Os determinadores abaixo virão apenas da leitura original mostrada nesta etapa.</p>}
          </>}

          {step === 2 && <>
            <p className="step-label">ETAPA 3 · IDENTIFICADORES</p><h2>Escolha quais campos reconhecem este tipo</h2><p className="rule-help">Prefira emissor/beneficiário junto de instalação, contrato ou cliente. Competência, vencimento e valor mudam de uma fatura para outra.</p>
            <div className="rule-field-picker">
              {availableFields.length ? availableFields.map((key) => <label key={key} className="rule-field-option"><input type="checkbox" checked={groups[0]?.includes(key) ?? false} onChange={() => toggleField(0, key)} /><span><strong>{fieldNames[key]}</strong><small>{stableFields.has(key) ? "Identidade relativamente estável" : "Dado que pode variar a cada mês"} · {candidates[key].normalized_value}</small></span></label>) : <p>Nenhum campo permitido foi lido neste documento.</p>}
            </div>
            {!validDocType && <p className="rule-warning">O tipo documental ainda não foi identificado pelo extrator; selecione outro exemplo com tipo lido.</p>}
          </>}

          {step === 3 && <>
            <p className="step-label">ETAPA 4 · CONDIÇÕES</p><h2>Defina combinações que precisam corresponder</h2><p className="rule-help">Dentro de cada grupo, todas as condições precisam corresponder. Grupos diferentes são alternativas OU e são avaliados separadamente.</p>
            <div className="rule-condition-groups">{groups.map((group, groupIndex) => <section className="rule-condition-group" key={`group-${groupIndex}`}><h3>{groupIndex === 0 ? "Todas estas condições" : `OU · alternativa ${groupIndex + 1}`}</h3>
              {availableFields.map((key) => <label key={key} className="rule-condition-row"><input type="checkbox" checked={group.includes(key)} onChange={() => toggleField(groupIndex, key)} /><span>{fieldNames[key]}</span>{group.includes(key) && <><select aria-label={`Operador ${fieldNames[key]}`} value={operators[`${groupIndex}:${key}`] ?? "eq"} onChange={(event) => { setOperators((current) => ({ ...current, [`${groupIndex}:${key}`]: event.target.value as "eq" | "in" | "contains" | "exists" })); setTestResult(null); }}><option value="eq">é igual a</option><option value="in">está em uma lista</option>{["issuer.name", "beneficiary.name"].includes(key) && <option value="contains">contém texto</option>}<option value="exists">está presente</option></select>{(operators[`${groupIndex}:${key}`] ?? "eq") !== "exists" && <input aria-label={`Valor esperado de ${fieldNames[key]}`} placeholder={(operators[`${groupIndex}:${key}`] ?? "eq") === "in" ? "Separe os valores por ponto e vírgula" : undefined} value={expectedValues[key] ?? candidates[key]?.normalized_value ?? ""} onChange={(event) => { setExpectedValues((current) => ({ ...current, [key]: event.target.value })); setTestResult(null); }} />}</>}</label>)}
              {groupIndex > 0 && <button className="button secondary remove-rule-group" type="button" onClick={() => updateGroups(groups.filter((_, index) => index !== groupIndex))}>Remover alternativa</button>}
            </section>)}</div>
            <button className="button secondary" type="button" onClick={() => updateGroups([...groups, []])} disabled={groups.length >= 10}>＋ Aceitar outra combinação (OU)</button>
            {variableCondition && <p className="rule-warning">Há dados variáveis nesta regra. Eles só corresponderão ao valor exato informado e podem limitar a regra a um período.</p>}
          </>}

          {step === 4 && <>
            <p className="step-label">ETAPA 5 · DESTINO E PERÍODO</p><h2>Revise o destino e o período de organização</h2><p className="rule-help">O caminho é apenas uma prévia local. Para mudar de conta, volte à primeira etapa; esta ação não cria pasta.</p>
            {target && <div className="destination-preview"><span>DESTINO SELECIONADO</span><strong>{target.name} · {target.folder_label} · destino v{target.destination_version}</strong><small>Documentos / {target.category} / {target.folder_label} / {target.kind === "account" ? "AAAA / MM pela competência" : "AAAA / MM pela emissão"}</small></div>}
            {target?.kind === "subject" && <label className="rule-select">Período para a estrutura ano/mês
              <select value={periodField} onChange={(event) => { setPeriodField(event.target.value as typeof periodField); setTestResult(null); }}><option value="organization_period">Mês de emissão extraído</option><option value="issued_on">Data de emissão extraída</option></select>
            </label>}
            {target?.kind === "account" && <div className="destination-preview"><span>COMPETÊNCIA</span><strong>Campo “competence” lido no documento</strong><small>Se estiver ausente, o teste não apresenta um destino de ano/mês. Vencimento não será usado como substituto.</small></div>}
            {target && <div className="destination-preview"><span>DESTINO LÓGICO</span><strong>Documentos / {target.category} / {target.folder_label} / {target.kind === "account" ? "AAAA / MM pela competência" : "AAAA / MM pela emissão"}</strong><small>A versão de destino atual é {target.destination_version}. Nenhum arquivo existente será reorganizado ao publicar.</small></div>}
            {!targets.length && <div className="empty-queue"><div><strong>Cadastre uma conta ou assunto primeiro</strong><small>O assistente usa destinos configurados, não caminhos digitados livremente.</small></div><button className="button secondary" type="button" onClick={() => onOpenTargets("accounts")}>Abrir contas</button></div>}
            <label className="rule-select">Nome desta regra<input value={name} maxLength={120} onChange={(event) => { setName(event.target.value); setTestResult(null); }} placeholder="Ex.: Conta de energia do apartamento" /></label>
            <p className="rule-warning">O rascunho começa com arquivamento automático desligado. Publicar habilita apenas sugestões locais.</p>
          </>}

          {step === 5 && <>
            <p className="step-label">ETAPA 6 · TESTAR</p><h2>Confira um positivo e um negativo</h2><p className="rule-help">O primeiro documento precisa corresponder. O segundo deve ser rejeitado. O teste fica vinculado ao hash do rascunho e à versão de leitura dos arquivos.</p>
            <div className="rule-test-pair"><div><span>POSITIVO</span><strong>{example?.name ?? "Exemplo selecionado"}</strong></div><label>NEGATIVO<select value={negativeId} onChange={(event) => { setNegativeId(event.target.value); setTestResult(null); }}><option value="">Escolha outro documento</option>{docs.filter((item) => item.id !== exampleId).map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label></div>
            <button className="save-button" type="button" disabled={!ruleExecutionEnabled || busy || !rule || !negativeId} onClick={() => void runTest()}>{busy ? "Testando…" : ruleExecutionEnabled ? "Salvar rascunho e testar" : "Teste indisponível"}</button>
            {testResult && <div className="rule-test-result"><h3>{testResult.can_publish ? "Teste aprovado" : "Teste precisa de ajuste"}</h3><p>Positivo: {testResult.positive_passed ? "correspondeu" : "não correspondeu"} · Negativo: {testResult.negative_passed ? "foi rejeitado" : "correspondeu ou ficou incerto"}</p>
              {[...testResult.positive, ...testResult.negative].map((item) => <details key={item.document_id}><summary>{item.name} · {stateLabel(item.decision === "match" ? "true" : item.decision === "no_match" ? "false" : "unknown")}</summary><p>Período: {item.period ?? "não identificado"} · Destino: {item.destination_preview?.join(" / ") ?? "aguardando período"}</p>{item.groups.map((group, index) => <div className="rule-condition-result" key={index}><strong>Alternativa {index + 1}: {stateLabel(group.state)}</strong>{group.conditions.map((condition, conditionIndex) => <small key={conditionIndex}>{fieldNames[condition.field] ?? condition.field}: {stateLabel(condition.state)}{condition.actual ? ` · lido: ${condition.actual}` : " · nenhum valor legível"}{condition.evidence ? ` · ${condition.evidence}` : ""}</small>)}</div>)}</details>)}
              {testResult.warnings.map((warning) => <p className="rule-warning" key={warning}>{warning}</p>)}
            </div>}
          </>}

          {step === 6 && <>
            <p className="step-label">ETAPA 7 · PUBLICAR</p><h2>Publique uma versão testada</h2><p className="rule-help">A publicação cria uma versão imutável para gerar sugestões. Não reclassifica o acervo antigo nem move arquivos.</p>
            <div className="rule-publish-card"><strong>{rule?.name ?? "Regra sem nome"}</strong><span>{target ? `${target.name} → ${target.folder_label}/AAAA/MM` : "Destino não selecionado"}</span><span>Arquivamento automático: desligado</span><span>Teste: {testResult?.can_publish && !isDirty ? "válido para este rascunho" : "execute novamente após editar"}</span></div>
            {isDirty && <p className="rule-warning">O rascunho mudou depois do teste. Faça um novo teste antes de publicar.</p>}
            <button className="save-button" type="button" disabled={!ruleExecutionEnabled || busy || !savedRule || !testResult?.can_publish || isDirty} onClick={() => void publish()}>{busy ? "Publicando…" : ruleExecutionEnabled ? savedRule?.current_version ? `Publicar versão ${savedRule.current_version + 1}` : "Publicar versão testada" : "Publicação indisponível"}</button>
          </>}

          <div className="rule-step-actions"><button className="button secondary" type="button" disabled={step === 0 || busy} onClick={() => setStep((current) => Math.max(0, current - 1))}>← Voltar</button>{step < 4 && <button className="save-button" type="button" disabled={!stepNextEnabled[step] || busy} onClick={() => { setError(""); setMessage(""); setStep((current) => Math.min(4, current + 1)); }}>Continuar →</button>}{step === 4 && <button className="save-button" type="button" disabled={!stepNextEnabled[step] || busy} onClick={() => { setError(""); setStep(5); }}>Continuar ao teste →</button>}{step === 5 && <button className="save-button" type="button" disabled={!testResult?.can_publish || busy} onClick={() => setStep(6)}>Continuar para publicar →</button>}</div>
        </div>
      </div>

      <section className="rules-list"><div className="target-list-heading"><h2>Regras salvas</h2><span>{rules.length}</span></div>{loading ? <p>Carregando…</p> : rules.length ? rules.map((item) => <article className="rule-saved-card" key={item.id}><div><strong>{item.name}</strong><small>{item.current_version ? `Versão publicada ${item.current_version}` : "Rascunho"} · {item.enabled ? "ativa para sugestões" : item.current_version ? "desativada" : "ainda não publicada"}</small></div><span>Autoarquivamento desligado</span><div className="rule-card-actions"><button className="button secondary" type="button" disabled={busy || !item.draft} onClick={() => void editRule(item)}>Editar regra</button>{item.current_version > 0 && <button className="button secondary" type="button" disabled={!ruleExecutionEnabled || busy} onClick={() => void toggleRule(item)}>{item.enabled ? "Desativar" : "Ativar"}</button>}</div></article>) : <p className="rule-help">Nenhuma regra foi publicada ainda.</p>}</section>
    </section>
  );
}
