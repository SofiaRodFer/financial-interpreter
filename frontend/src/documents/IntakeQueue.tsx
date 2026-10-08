import styled from "styled-components";
import type { DocumentIntakeStatus } from "./types";

export type IntakeQueueStage = "waiting" | "uploading" | DocumentIntakeStatus | "failed";

export type IntakeQueueEntry = {
  id: string;
  file?: File;
  fileName: string;
  idempotencyKey?: string;
  stage: IntakeQueueStage;
  receiptId?: string;
  documentId?: string;
  message?: string;
};

const Panel = styled.section`
  margin-top: 14px;
  padding: 15px;
  border: 1px solid ${({ theme }) => theme.colors.border};
  border-radius: 10px;
  color: ${({ theme }) => theme.colors.text};
  background: ${({ theme }) => theme.colors.surface};
`;

const Heading = styled.div`
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;

  h2 {
    margin: 0;
    font-size: 13px;
  }

  p {
    margin: 0;
    color: ${({ theme }) => theme.colors.textMuted};
    font-size: 10px;
  }

  @media (max-width: 640px) {
    align-items: flex-start;
    flex-direction: column;
    gap: 4px;
  }
`;

const List = styled.ul`
  display: grid;
  gap: 7px;
  margin: 0;
  padding: 0;
  list-style: none;
`;

const EmptyState = styled.p`
  margin: 0;
  padding: 11px;
  border: 1px dashed ${({ theme }) => theme.colors.border};
  border-radius: 8px;
  color: ${({ theme }) => theme.colors.textMuted};
  background: ${({ theme }) => theme.colors.surfaceSubtle};
  font-size: 10px;
  line-height: 1.5;
`;

const Row = styled.li`
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 12px;
  padding: 9px 10px;
  border: 1px solid ${({ theme }) => theme.colors.border};
  border-radius: 8px;
  background: ${({ theme }) => theme.colors.surfaceSubtle};

  @media (max-width: 520px) {
    grid-template-columns: 1fr;
  }
`;

const FileDetails = styled.div`
  min-width: 0;

  strong,
  small {
    display: block;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  strong {
    font-size: 11px;
    font-weight: 650;
  }

  small {
    margin-top: 3px;
    color: ${({ theme }) => theme.colors.textMuted};
    font-size: 10px;
  }
`;

const RowActions = styled.div`
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 7px;
`;

const Badge = styled.span<{ $stage: IntakeQueueStage }>`
  padding: 5px 8px;
  border-radius: 99px;
  color: ${({ theme, $stage }) =>
    $stage === "completed" ? theme.colors.success
      : $stage === "needs_attention" || $stage === "failed" ? theme.colors.danger
        : $stage === "queued" || $stage === "receiving" ? theme.colors.warning
          : theme.colors.accent};
  background: ${({ theme, $stage }) =>
    $stage === "completed" ? theme.colors.successSurface
      : $stage === "needs_attention" || $stage === "failed" ? theme.colors.dangerSurface
        : $stage === "queued" || $stage === "receiving" ? theme.colors.warningSurface
          : theme.colors.accentSubtle};
  font-size: 9px;
  font-weight: 750;
  white-space: nowrap;
`;

const ActionButton = styled.button`
  min-height: 28px;
  padding: 0 8px;
  border: 1px solid ${({ theme }) => theme.colors.border};
  border-radius: 6px;
  color: ${({ theme }) => theme.colors.accent};
  background: ${({ theme }) => theme.colors.surface};
  font-size: 9px;
  font-weight: 650;

  &:hover:not(:disabled) {
    border-color: ${({ theme }) => theme.colors.focus};
    background: ${({ theme }) => theme.colors.accentSubtle};
  }

  &:disabled {
    cursor: wait;
    opacity: 0.6;
  }
`;

const stageLabels: Record<IntakeQueueStage, string> = {
  waiting: "Aguardando envio",
  uploading: "Enviando",
  receiving: "Registrando",
  queued: "Na fila de leitura",
  completed: "Pronto para revisão",
  needs_attention: "Precisa de atenção",
  failed: "Falha no envio",
};

function entryMessage(entry: IntakeQueueEntry, hosted: boolean): string {
  if (entry.message) return entry.message;
  if (entry.stage === "completed") {
    return hosted ? "Leitura concluída; confira a classificação no documento." : "Arquivo salvo no acervo local.";
  }
  if (entry.stage === "queued" || entry.stage === "receiving") {
    return "Recebido pelo backend. A leitura e a classificação ainda estão em andamento.";
  }
  if (entry.stage === "needs_attention") return "O original foi preservado e precisa de revisão manual.";
  if (entry.stage === "failed") return "Tente novamente com o mesmo arquivo para manter a idempotência.";
  return "O original será preservado durante a leitura.";
}

export default function IntakeQueue({
  entries,
  hosted,
  busy,
  onRetry,
  onCheck,
  onDismiss,
}: {
  entries: IntakeQueueEntry[];
  hosted: boolean;
  busy: boolean;
  onRetry: (id: string) => void;
  onCheck: (id: string) => void;
  onDismiss: (id: string) => void;
}) {
  return (
    <Panel aria-label="Acompanhamento de envios recentes">
      <Heading>
        <h2>Envios recentes</h2>
        <p>{hosted
          ? "Acompanhe o recebimento e a leitura. A classificação ainda precisa de conferência."
          : "Acompanhe o resultado do envio. A classificação ainda precisa de conferência."}</p>
      </Heading>
      {entries.length ? (
        <List>
          {entries.slice(0, 8).map((entry) => (
            <Row key={entry.id}>
              <FileDetails>
                <strong title={entry.fileName}>{entry.fileName}</strong>
                <small>{entryMessage(entry, hosted)}</small>
              </FileDetails>
              <RowActions>
                <Badge $stage={entry.stage} role="status">{stageLabels[entry.stage]}</Badge>
                {((entry.stage === "failed" && entry.file) || entry.stage === "queued" || entry.stage === "receiving") && (
                  <ActionButton
                    type="button"
                    disabled={busy}
                    onClick={() => entry.stage === "failed" ? onRetry(entry.id) : onCheck(entry.id)}
                  >
                    {entry.stage === "failed" ? "Tentar novamente" : "Verificar"}
                  </ActionButton>
                )}
                <ActionButton type="button" disabled={busy} onClick={() => onDismiss(entry.id)}>
                  Remover
                </ActionButton>
              </RowActions>
            </Row>
          ))}
        </List>
      ) : (
        <EmptyState>Quando você enviar uma fatura, comprovante ou nota fiscal, o estado de leitura e revisão aparecerá aqui.</EmptyState>
      )}
    </Panel>
  );
}
