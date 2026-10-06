# Integração de investimentos — Pluggy API

Consulta atualizada em 06/10/2026 na documentação oficial da Pluggy.

## Recursos disponíveis

- `GET /investments?itemId={itemId}` lista os investimentos coletados para uma conexão. Aceita paginação e filtro por tipo: `COE`, `EQUITY`, `ETF`, `FIXED_INCOME`, `MUTUAL_FUND`, `SECURITY` e `OTHER`.
- `GET /investments/{id}` retorna os detalhes de uma posição, incluindo saldo, quantidade, valor, valores originais, lucro e taxas quando a instituição disponibiliza esses campos.
- `GET /investments/{id}/transactions` retorna as movimentações da posição de forma paginada.
- `GET /accounts` também pode trazer valores de investimento no objeto `bankData`: `automaticallyInvestedBalance` e, quando suportado pela instituição, `reservedBalances` com valores discriminados por cofrinho. A documentação chama esses últimos de saldos reservados, como caixinhas/cofrinhos ou valores retidos.
- `GET /accounts/{id}/balance` consulta saldo em tempo real e pode retornar `automaticallyInvestedBalance`, mas só está disponível para conectores Open Finance e compartilha limites de uso com a sincronização completa. A aplicação não faz uma chamada adicional por conta: aproveita os valores já presentes em `/accounts` durante a sincronização.

O conector consulta `/investments` por item e também converte os saldos de investimento expostos em `/accounts` em snapshots locais. Os saldos da conta são exibidos separadamente da carteira detalhada: como a Pluggy não fornece uma relação universal entre um cofrinho/valor agregado e cada ativo de `/investments`, somá-los poderia duplicar patrimônio. Quando um cofrinho deixa de ser reportado, uma nova fotografia com saldo zero encerra o valor anterior. Aportes e resgates das transações bancárias continuam sendo apenas fluxo de caixa, não retorno.

Fontes:

- https://v2.docs.pluggy.ai/en/reference/investment/investments-list
- https://v2.docs.pluggy.ai/en/reference/investment/investments-retrieve
- https://v2.docs.pluggy.ai/en/reference/account/accounts-retrieve
- https://docs.pluggy.ai/en/reference/account/account-balance-get
- https://v2.docs.pluggy.ai/en/docs/guides/sandbox
