# Pesquisa de referência — dashboard financeiro pessoal

Data: 07/09/2026  
Escopo: orientar a evolução da aba **Análise** do Interpretador Financeiro, sem alterar a tabela de transações ofensoras.

## Decisão de produto

A dashboard deve priorizar decisões mensais, não apenas visualizações: entender de onde vem a receita, quanto é seguro comprometer no próximo mês, onde os gastos crescem e quanto está sendo direcionado a investimentos.

O primeiro incremento terá três novos blocos:

1. **Receitas**: total, composição por subcategoria, principais fontes e evolução mensal.
2. **Fluxo de caixa**: receita, despesas, aportes e saldo disponível; o planejamento passará a separar investimento de consumo.
3. **Investimentos**: aportes, resgates/proventos quando classificados e distribuição por tipo (ações, renda fixa, reserva e outros).

Não será apresentada uma taxa de rentabilidade ou “crescimento patrimonial” como fato até que a aplicação tenha pelo menos dois saldos/posições de investimento em datas distintas. Fluxos de aporte indicam capital direcionado, mas não medem valorização de carteira.

## Evidências e implicações

- O toolkit do CFPB separa rastreamento de receita, gastos, contas e orçamento de fluxo de caixa; o fluxo de caixa também considera **quando** os recursos entram e saem. Isso apoia uma visão de receita, despesa e saldo projetado, em vez de apenas total mensal. [CFPB — Your Money, Your Goals](https://www.consumerfinance.gov/consumer-tools/educator-tools/your-money-your-goals/toolkit/); [CFPB — Cash Flow Budget](https://files.consumerfinance.gov/f/documents/cfpb_ymyg_a-financial-empowerment-toolkit_large-print.pdf)
- O CFPB trata orçamento como definição de metas realistas para o uso futuro da receita. Por isso, a app deve expor projeções como referência e não como recomendação financeira determinística.
- A FINRA define retorno total como variação de valor mais renda dividida pelo investimento e recomenda retorno anualizado para comparar horizontes diferentes. Logo, não devemos chamar aportes líquidos de “retorno”. [FINRA — Evaluating Performance](https://www.finra.org/investors/investing/investing-basics/evaluating-performance)
- A Investor.gov recomenda observar alocação e diversificação, pois a composição pode mudar com o tempo. A distribuição de aportes por classe é útil já; indicadores de desvio de alocação dependem de um alvo definido pela usuária e de posições/saldos confiáveis. [Investor.gov — Asset Allocation and Diversification](https://www.investor.gov/introduction-investing/getting-started/asset-allocation)
- Uma revisão acadêmica de 144 dashboards aponta que conteúdo, composição, interação e uso de espaço são decisões interdependentes. A interface deve ter blocos pequenos, comparáveis e acionáveis, com personalização por seção — padrão já adotado pela app. [Bach et al. — Dashboard Design Patterns](https://arxiv.org/abs/2205.00757)

## Limitações atuais

- A API integrada disponibiliza transações e contas, mas a app ainda não persiste uma série histórica de saldos/posições de investimentos.
- A classificação é requisito para análises por receita e investimento. Itens não classificados devem continuar visíveis como cobertura pendente, sem contaminar rankings específicos.
- Rendimentos, dividendos e resgates dependem de serem classificados em categorias de receita/investimento para integrarem os indicadores corretos.

## Próximo passo técnico

Implementar a visão de fluxos (receitas e aportes) agora e, em uma etapa posterior, armazenar snapshots de saldo/posição por conta de investimento a cada sincronização. Só então exibir evolução patrimonial e rentabilidade, com rótulo claro sobre a metodologia.
