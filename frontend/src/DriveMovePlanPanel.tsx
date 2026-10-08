import { useEffect, useState } from "react";
import styled from "styled-components";
import { documentsApi } from "./api";
import type { DocumentItem, DriveMovePlanPreview } from "./types";

const Panel = styled.section`
  grid-column: 1 / -1;
  display: grid;
  gap: 12px;
  padding: 16px;
  border: 1px solid ${({ theme }) => theme.colors.border};
  border-radius: 12px;
  background: ${({ theme }) => theme.colors.surfaceSubtle};
`;

const Heading = styled.div`
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;

  h3 {
    margin: 0;
    color: ${({ theme }) => theme.colors.text};
    font-size: 14px;
  }

  p {
    margin: 5px 0 0;
    color: ${({ theme }) => theme.colors.textSecondary};
    font-size: 12px;
    line-height: 1.5;
  }
`;

const PlanDetails = styled.dl`
  display: grid;
  grid-template-columns: minmax(110px, 0.35fr) minmax(0, 1fr);
  gap: 8px 14px;
  margin: 0;
  padding: 12px;
  border: 1px solid ${({ theme }) => theme.colors.border};
  border-radius: 9px;
  background: ${({ theme }) => theme.colors.surface};

  dt {
    color: ${({ theme }) => theme.colors.textSecondary};
    font-size: 11px;
  }

  dd {
    min-width: 0;
    margin: 0;
    color: ${({ theme }) => theme.colors.text};
    font-size: 12px;
    overflow-wrap: anywhere;
  }

  code {
    color: ${({ theme }) => theme.colors.textSecondary};
    font-size: 10px;
  }

  @media (max-width: 560px) {
    grid-template-columns: 1fr;
    gap: 4px;

    dd:not(:last-child) {
      margin-bottom: 8px;
    }
  }
`;

const Actions = styled.div`
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
`;

const ActionButton = styled.button`
  min-height: 38px;
  padding: 0 13px;
  border: 1px solid ${({ theme }) => theme.colors.accent};
  border-radius: 8px;
  color: ${({ theme }) => theme.colors.textOnAccent};
  background: ${({ theme }) => theme.colors.accent};
  font-size: 12px;
  font-weight: 700;

  &:hover:not(:disabled) {
    background: ${({ theme }) => theme.colors.accentStrong};
  }

  &:disabled {
    cursor: not-allowed;
    opacity: 0.58;
  }
`;

const ConfirmLabel = styled.label`
  display: flex;
  align-items: flex-start;
  gap: 8px;
  color: ${({ theme }) => theme.colors.textSecondary};
  font-size: 12px;
  line-height: 1.45;

  input {
    flex: 0 0 auto;
    margin-top: 2px;
    accent-color: ${({ theme }) => theme.colors.accent};
  }
`;

const Notice = styled.p<{ $tone?: "muted" | "warning" | "success" | "danger" }>`
  margin: 0;
  color: ${({ theme, $tone }) => {
    if ($tone === "warning") return theme.colors.warning;
    if ($tone === "success") return theme.colors.success;
    if ($tone === "danger") return theme.colors.danger;
    return theme.colors.textSecondary;
  }};
  font-size: 12px;
  line-height: 1.5;
`;

function formatExpiry(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "horário não identificado";
  return new Intl.DateTimeFormat("pt-BR", {
    dateStyle: "short",
    timeStyle: "short",
  }).format(date);
}

export default function DriveMovePlanPanel({
  document,
  enabled,
  classificationDirty,
}: {
  document: DocumentItem;
  enabled: boolean;
  classificationDirty: boolean;
}) {
  const [preview, setPreview] = useState<DriveMovePlanPreview | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    setPreview(null);
    setConfirmed(false);
    setJobId(null);
    setError("");
  }, [document.id, document.revision]);

  const classificationReady = Boolean(
    document.classification.confirmed &&
    document.classification.target_id &&
    document.classification.period,
  );
  const expiresAt = preview ? Date.parse(preview.expires_at) : Number.NaN;
  const expired = preview !== null && (!Number.isFinite(expiresAt) || expiresAt <= Date.now());

  async function createPreview() {
    setBusy(true);
    setError("");
    setJobId(null);
    setConfirmed(false);
    try {
      setPreview(await documentsApi.createDriveMovePreview(document.id, document.revision));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível criar a prévia.");
    } finally {
      setBusy(false);
    }
  }

  async function approve() {
    if (!preview || !confirmed) return;
    if (Date.parse(preview.expires_at) <= Date.now()) {
      setConfirmed(false);
      setError("Esta prévia expirou. Gere uma nova antes de aprovar.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const result = await documentsApi.approveDriveMovePlan(preview);
      setJobId(result.job_id);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Não foi possível enfileirar a movimentação.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel aria-labelledby="drive-move-heading">
      <Heading>
        <div>
          <h3 id="drive-move-heading">Arquivar no Google Drive</h3>
          <p>A classificação não move arquivos. A movimentação só começa depois de revisar e aprovar uma prévia.</p>
        </div>
      </Heading>

      {!enabled ? (
        <Notice role="status">
          A prévia ainda não está habilitada neste acervo. O arquivo precisa estar registrado no Drive e o backend precisa ter uma conexão de arquivamento configurada.
        </Notice>
      ) : (
        <>
          {!classificationReady && <Notice $tone="warning">Confirme uma categoria, um destino e a competência antes de gerar a prévia.</Notice>}
          {classificationDirty && <Notice $tone="warning">Salve as alterações de classificação antes de gerar ou aprovar a prévia.</Notice>}

          {preview && (
            <PlanDetails aria-label="Detalhes da prévia de movimentação">
              <dt>Documento</dt><dd>{preview.document_name}</dd>
              <dt>Origem atual</dt><dd>{preview.source_folder_name} <code>({preview.source_folder_id})</code></dd>
              <dt>Destino</dt><dd>{preview.target_path.join(" / ")}</dd>
              <dt>Competência</dt><dd>{preview.period}</dd>
              <dt>Prévia válida até</dt><dd><time dateTime={preview.expires_at}>{formatExpiry(preview.expires_at)}</time></dd>
            </PlanDetails>
          )}

          {preview && !jobId && !expired && (
            <ConfirmLabel>
              <input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />
              <span>Confirmo mover este arquivo da pasta de origem exibida para o destino acima.</span>
            </ConfirmLabel>
          )}
          {expired && <Notice $tone="warning">Esta prévia expirou. Gere uma nova antes de aprovar.</Notice>}
          {jobId && <Notice $tone="success" role="status">Aprovação registrada e movimentação enfileirada. Identificador do job: {jobId}.</Notice>}
          {error && <Notice $tone="danger" role="alert">{error}</Notice>}

          <Actions>
            <ActionButton
              type="button"
              onClick={() => void createPreview()}
              disabled={busy || classificationDirty || !classificationReady || Boolean(jobId)}
            >
              {busy && !confirmed ? "Gerando prévia…" : preview ? "Atualizar prévia" : "Gerar prévia"}
            </ActionButton>
            {preview && !jobId && (
              <ActionButton
                type="button"
                onClick={() => void approve()}
                disabled={busy || !confirmed || expired || classificationDirty}
              >
                {busy && confirmed ? "Enfileirando…" : "Aprovar movimentação"}
              </ActionButton>
            )}
          </Actions>
        </>
      )}
    </Panel>
  );
}
