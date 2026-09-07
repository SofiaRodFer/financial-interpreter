# Integração de investimentos — Pluggy API

Consulta realizada em 07/09/2026 na documentação oficial da Pluggy.

## Recursos disponíveis

- `GET /investments?itemId={itemId}` lista os investimentos coletados para uma conexão. Aceita paginação e filtro por tipo: `COE`, `EQUITY`, `ETF`, `FIXED_INCOME`, `MUTUAL_FUND`, `SECURITY` e `OTHER`.
- `GET /investments/{id}` retorna os detalhes de uma posição, incluindo saldo, quantidade, valor, valores originais, lucro e taxas quando a instituição disponibiliza esses campos.
- `GET /investments/{id}/transactions` retorna as movimentações da posição de forma paginada.

O conector já possui o `itemId` durante a coleta da Pluggy. A próxima implementação deve consultar a lista para cada item sincronizado, salvar snapshots locais datados de saldo/posição e, então, usar os snapshots para calcular evolução patrimonial e rentabilidade. Aportes e resgates das transações bancárias continuam sendo apenas fluxo de caixa, não retorno.

Fontes:

- https://docs.pluggy.ai/reference/investments-list
- https://docs.pluggy.ai/reference/investments-retrieve
- https://docs.pluggy.ai/docs/investments
