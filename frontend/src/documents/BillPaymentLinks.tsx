import { useEffect, useMemo, useState } from "react";
import { documentsApi } from "./api";
import type { BillPaymentGroup, DocumentItem } from "./types";

type Props = {
  selected: DocumentItem;
  documents: DocumentItem[];
  ready: boolean;
  busy: boolean;
  onRefresh: (id: string) => Promise<void>;
  onMessage: (message: string) => void;
  onError: (message: string) => void;
};

function roleFor(document: DocumentItem): "bill" | "payment_receipt" | null {
  if (!document.classification.confirmed || document.classification.category !== "Contas") return null;
  if (["bill", "bank_slip"].includes(document.classification.document_type)) return "bill";
  if (document.classification.document_type === "payment_receipt") return "payment_receipt";
  return null;
}

function roleLabel(role: "bill" | "payment_receipt"): string {
  return role === "bill" ? "Fatura ou boleto" : "Comprovante de pagamento";
}

export default function BillPaymentLinks({
  selected,
  documents,
  ready,
  busy,
  onRefresh,
  onMessage,
  onError,
}: Props) {
  const groups = selected.bill_payment_groups ?? [];
  const group = groups[0];
  const selectedRole = roleFor(selected);
  const hasBill = group?.members.some((member) => member.role === "bill") ?? false;
  const expectedRole = group ? (hasBill ? "payment_receipt" : "bill") : selectedRole === "bill" ? "payment_receipt" : "bill";
  const candidates = useMemo(
    () => documents.filter((item) => item.id !== selected.id && roleFor(item) === expectedRole
      && !group?.members.some((member) => member.document_id === item.id)),
    [documents, expectedRole, group, selected.id],
  );
  const [candidateId, setCandidateId] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [linking, setLinking] = useState(false);

  useEffect(() => {
    setCandidateId("");
    setConfirmed(false);
  }, [selected.id, group?.id, group?.revision]);

  async function link() {
    if (!candidateId || !selectedRole || !selected.classification.confirmed) return;
    setLinking(true);
    onError("");
    onMessage("");
    try {
      const related = await documentsApi.get(candidateId);
      const relatedGroups = related.bill_payment_groups ?? [];
      if (relatedGroups.length) {
        throw new Error("Este documento já pertence a outra cobrança. Abra-o e revise o vínculo atual.");
      }
      let updated: BillPaymentGroup;
      const payload = {
        related_document_id: related.id,
        expected_revision: selected.revision,
        related_expected_revision: related.revision,
        confirm: true as const,
      };
      if (group) {
        updated = await documentsApi.addPaymentGroupMember(selected.id, group.id, {
          ...payload,
          expected_group_revision: group.revision,
        });
      } else {
        updated = await documentsApi.createPaymentGroup(selected.id, payload);
      }
      await onRefresh(selected.id);
      setConfirmed(false);
      setCandidateId("");
      onMessage(`Vínculo salvo. A cobrança agora contém ${updated.members.length} documento(s); os originais continuam independentes.`);
    } catch (reason) {
      onError(reason instanceof Error ? reason.message : "Não foi possível vincular os documentos.");
    } finally {
      setLinking(false);
    }
  }

  async function unlink(memberId: string) {
    if (!group) return;
    setLinking(true);
    onError("");
    onMessage("");
    try {
      await documentsApi.removePaymentGroupMember(selected.id, group.id, memberId, group.revision);
      await onRefresh(selected.id);
      onMessage("Documento desvinculado. O original e o histórico do vínculo foram preservados.");
    } catch (reason) {
      onError(reason instanceof Error ? reason.message : "Não foi possível remover o vínculo.");
    } finally {
      setLinking(false);
    }
  }

  return (
    <section className="document-links-card" aria-label="Vínculos da cobrança">
      <div className="document-links-heading">
        <div><p className="step-label">DOCUMENTOS RELACIONADOS</p><h3>Fatura e comprovantes</h3></div>
        {group && <span className="review-pill done">{group.members.length} arquivos</span>}
      </div>
      {!ready ? (
        <p className="rule-help">Atualize o acervo executando <code>financial-interpreter init-documents</code> para habilitar vínculos. Seus arquivos e classificações não serão alterados.</p>
      ) : !selectedRole ? (
        <p className="rule-help">Salve primeiro a classificação como fatura, boleto ou comprovante de pagamento em Contas.</p>
      ) : (
        <>
          {group && <div className="document-group-members">
            {group.members.map((member) => (
              <div className="document-group-member" key={member.document_id}>
                <span className="group-member-mark" aria-hidden="true">{member.role === "bill" ? "▤" : "✓"}</span>
                <span className="group-member-info"><strong>{member.name}</strong><small>{roleLabel(member.role)}{member.competence ? ` · competência ${member.competence}` : ""}</small></span>
                {member.document_id !== selected.id && <button className="unlink-button" type="button" disabled={busy || linking} onClick={() => void unlink(member.document_id)}>Desvincular</button>}
              </div>
            ))}
          </div>}
          <p className="rule-help">A ligação é manual e reversível. Valor, data ou nome parecido não criam vínculos automaticamente.</p>
          {candidates.length > 0 ? <div className="link-candidate-form">
            <label className="rule-select">{group ? (hasBill ? "Adicionar comprovante" : "Adicionar fatura ou boleto") : "Escolha o documento correspondente"}
              <select value={candidateId} onChange={(event) => { setCandidateId(event.target.value); setConfirmed(false); }}>
                <option value="">Selecione um documento</option>
                {candidates.map((item) => <option value={item.id} key={item.id}>{item.name} · {roleLabel(expectedRole)}</option>)}
              </select>
            </label>
            <label className="link-confirm"><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />Confirmo que os documentos pertencem à mesma cobrança.</label>
            <button className="button secondary" type="button" disabled={!candidateId || !confirmed || busy || linking} onClick={() => void link()}>{linking ? "Salvando vínculo…" : group ? "Adicionar documento" : "Vincular documentos"}</button>
          </div> : <p className="empty-inline">{group ? "Não há outros documentos elegíveis entre os carregados." : "Envie e classifique uma fatura e um comprovante para vinculá-los."}</p>}
          <small className="local-only document-links-local">● Relação guardada somente neste Mac; nenhuma movimentação no Drive.</small>
        </>
      )}
    </section>
  );
}
