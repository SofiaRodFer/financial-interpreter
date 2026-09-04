# Plano de implementação — Interpretador Financeiro

Status: concluído
Última atualização: 2026-09-01

Este documento é a fonte persistente do plano. Ele deve ser atualizado ao final de cada lote de implementação, antes do respectivo commit. A aplicação deve continuar funcionando durante a migração e nenhuma decisão manual existente pode ser perdida.

## Objetivo

Consolidar dados da API Pluggy, do fallback Meu Pluggy, de PDFs Bradesco e de lançamentos manuais; normalizar e deduplicar as transações; classificar em etapas; importar o histórico agregado da planilha; e exportar somente lançamentos tratados para a aba `Transacoes` do Google Sheets.

## Decisões de produto

- A API oficial do Pluggy é a fonte principal. O Meu Pluggy é fallback e só deve ser usado quando a API não estiver disponível.
- A classificação fornecida pela Pluggy é sugestão. A classificação manual da usuária ou uma regra criada pela usuária é autoritativa.
- Pagamentos de fatura e transações entre contas da própria usuária podem aparecer para auditoria, mas devem ser classificadas como autotransferências e não entrar no conjunto de despesas exportáveis.
- A aba de destino do Google Sheets é `Transacoes`; as demais abas não serão alteradas.
- O ID da transação e o `source_key` interno são estáveis e servem para idempotência. Aliases nunca substituem IDs internos.
- A precedência de configuração é: override salvo pela interface, valor do `.env`, valor padrão.
- Segredos permanecem no macOS Keychain. O navegador recebe apenas estado mascarado e metadados de origem.
- O histórico mensal da planilha não contém o dia da compra. O importador preservará `period` e `date_precision=month`, sem inventar uma data exata.

## Fases e checklist

### Fase 0 — Segurança da mudança e baseline

- [x] Registrar este plano no repositório.
- [x] Confirmar estado limpo/alterações pré-existentes antes de cada commit.
- [x] Criar fixtures pequenos e determinísticos para Pluggy, PDF, regras, CSV e Google Sheets.
- [x] Fazer backup automático do SQLite antes de migrações.
- [x] Manter compatibilidade com o banco existente.

### Fase 1 — Modelo de dados e configuração

- [x] Ampliar `Transaction` com timestamp original, status correto, metadados Pluggy, origem da classificação e dados de exportação.
- [x] Criar tabela de contas com dados da origem e alias local.
- [x] Criar armazenamento de overrides não secretos.
- [x] Centralizar resolução UI > `.env` > default.
- [x] Criar migração incremental e backfill de contas existentes.
- [x] Preservar decisões manuais, junções, separações, exclusões e regras.

### Fase 2 — Coletor Pluggy e fallback

- [x] Mapear `POSTED`/`PENDING` e demais campos do payload oficial.
- [x] Converter timestamps UTC para `America/Sao_Paulo`, preservando o original.
- [x] Persistir contas retornadas pela API.
- [x] Manter `paymentData`, `merchant`, `creditCardMetadata` e metadados de operação quando disponíveis.
- [x] Aplicar fallback somente quando a sincronização API falhar.
- [x] Manter o fallback somente para falha da API e remover cópias `meu_pluggy` quando a API sincronizar com sucesso.
- [x] Exibir fonte, status e detalhes técnicos para investigação de transações.

### Fase 3 — Interpretador histórico da planilha

- [x] Implementar leitor de XLSX local.
- [x] Implementar leitor Google Sheets com aba configurável, padrão `Listas de itens`.
- [x] Detectar a hierarquia despesa → transação → subcategoria a partir da estrutura de linhas mescladas.
- [x] Detectar meses pelo cabeçalho mensal.
- [x] Ignorar linhas de total, percentuais e resumos.
- [x] Implementar parser aritmético seguro sem `eval`.
- [x] Decompor expressões aditivas em componentes individuais.
- [x] Avaliar subexpressões literais como `(244/3)`.
- [x] Marcar referências, funções não suportadas e inconsistências como ambíguas.
- [x] Validar a soma dos componentes contra o valor efetivo da célula.
- [x] Usar chave estável por planilha, aba, célula e índice de componente.
- [x] Reconciliar alteração, inclusão e remoção de componentes sem duplicar.
- [x] Expor preview e relatório JSON; CSV pode ser lido pela CLI e pela tela de importação.

### Fase 4 — Google Sheets `Transacoes`

- [x] Alterar configuração padrão de destino para `Transacoes`.
- [x] Definir cabeçalho completo, incluindo fonte, IDs, datas, contas, categorias e metadados úteis.
- [x] Inicializar a aba vazia sem tocar em outras abas.
- [x] Aceitar colunas adicionais existentes na aba.
- [x] Fazer upsert em lote por `id`/`source_key`.
- [x] Atualizar somente linhas alteradas.
- [x] Persistir hash e horário da última exportação.
- [x] Excluir da exportação transações desconsideradas, substituídas ou sem classificação autoritativa.
- [x] Mostrar inseridas, atualizadas, inalteradas e falhas na interface.
- [x] Adicionar retentativa para erros transitórios e modo de prévia.

### Fase 5 — Configurações e aliases

- [x] Criar tela de configurações com Pluggy, Meu Pluggy, Google Sheets, preferências e contas.
- [x] Mostrar valores do `.env` mascarados e com indicação de origem.
- [x] Permitir substituir/remover overrides.
- [x] Guardar tokens e segredos no Keychain.
- [x] Adicionar teste de conexão e reautorização Google.
- [x] Permitir nomear contas UUID, contas nomeadas, cartões e contas manuais.
- [x] Mostrar alias no review, classificação e exportação, preservando o ID original.

### Fase 6 — Regras e classificação

- [x] Corrigir o falso erro de criação de regras capturando o formulário antes do `await`.
- [x] Diferenciar erro de criação de erro posterior de atualização da tela.
- [x] Tornar criação de regras idempotente.
- [x] Manter categorias sugeridas pela Pluggy visíveis até decisão autoritativa.
- [x] Manter classificação em três etapas.
- [x] Adicionar seletor de visualização padrão/árvore.
- [x] Implementar árvore da esquerda para a direita, com subcategorias à esquerda, categorias de transação no centro, despesas à direita e drop apenas em folhas.
- [x] Destacar apenas destinos compatíveis durante o arraste.
- [x] Preservar período e ordenação da tela inicial.
- [x] Oferecer clique como alternativa ao drag-and-drop.

### Fase 7 — Revisão e aparência

- [x] Remover edição de categoria da tela de revisão.
- [x] Mostrar caminho de classificação como breadcrumb somente leitura.
- [x] Formatar datas como `dd/mm/aaaa` sem deslocamento de timezone.
- [x] Uniformizar `select` e textbox com o mesmo estilo visual.
- [x] Exibir fonte, alias, status e detalhes Pluggy sem sobrecarregar a tabela.
- [x] Validar a experiência na janela standalone/WebKit.

### Fase 8 — Verificação final

- [x] Rodar suíte unitária e integração.
- [x] Testar reexecução de cada importador.
- [x] Testar falha API com fallback.
- [x] Testar exportação contra aba vazia e aba já populada.
- [x] Testar regras no Safari/WebKit.
- [x] Testar árvore com centenas de transações.
- [x] Fazer smoke test da aplicação standalone.
- [x] Atualizar README e documentação operacional.

### Fase 9 — Análise financeira

- [x] Criar endpoint dedicado para analisar o período selecionado sem alterar o conjunto de transações.
- [x] Calcular entradas, despesas, saldo líquido, média de gasto e quantidade de lançamentos considerados.
- [x] Exibir rankings por categoria de despesa, categoria de transação e subcategoria.
- [x] Exibir transações ofensoras e evolução mensal do período.
- [x] Criar projeção de ritmo mensal, entradas previstas, despesas previstas e disponibilidade após despesas fixas.
- [x] Permitir comparação com outro período, mantendo os períodos separados e exibindo variações.
- [x] Permitir escolher seções visíveis e gráfico de barras ou rosca, persistindo a preferência localmente.
- [x] Usar a mesma seleção de período da aplicação e manter a interface responsiva.
- [x] Ocultar UUIDs brutos de contas na tela de revisão, mantendo aliases e nomes legíveis.

## Verificação final executada em 2026-08-31

- `57 passed` na suíte de testes unitários e de integração.
- Sintaxe JavaScript validada com `node --check` e módulos Python validados com
  `py_compile`.
- A API oficial foi verificada como fonte prioritária, com teste específico que
  garante que o fallback não é chamado quando a API conclui com sucesso.
- Foram testados retry para erros transitórios, prévia sem escrita, aba vazia,
  aba populada, atualização somente de linha alterada e reexecução idempotente
  de CSV e PDF Bradesco.
- Smoke test da UI com 300 transações confirmou o período e a ordenação
  compartilhados, datas em `dd/mm/aaaa`, controles uniformes, revisão sem editor
  de categoria, configurações e árvore em três colunas com destinos folha.
- As regras usam controles HTML nativos e foram exercitadas no mesmo DOM usado
  pelo shell WebKit; a build standalone macOS foi concluída e o bundle contém
  identificador, executável e ícone corretos. Uma validação visual manual em
  Safari separado continua recomendável quando houver um ambiente Safari de
  teste, mas não bloqueia o MVP local.
- O aplicativo nativo foi gerado em `Financial Interpreter.app`; a UI web local
  também foi deixada disponível em `http://127.0.0.1:8765/`.

## Atualização operacional em 2026-09-01

- Foi criado o backup recuperável
  `data/financial_interpreter.sqlite3.pre-api-clean-slate-2026-09-01.bak`.
- A tabela local de transações foi limpa a pedido da usuária e sincronizada
  novamente pela API oficial: `1283` registros, todos com `source=pluggy_api`.
- A rotina de sincronização passou a apagar cópias `meu_pluggy` após sucesso da
  API, evitando que uma recuperação do fallback contamine a lista canônica.
- A árvore de classificação foi invertida para `subcategoria → categoria de
  transação → categoria de despesa`; somente os nós de subcategoria são
  elementos interativos.
- O painel `Análise` foi adicionado à UI. Ele usa apenas transações válidas e
  não desconsideradas, exclui autotransferências e lançamentos substituídos,
  e não trata a categoria sugerida pela Pluggy como classificação autoritativa.
- A API `/api/analysis` aceita o período principal e, opcionalmente, um período
  de comparação. O painel apresenta KPIs, planejamento, rankings, evolução e
  maiores gastos, com seções e modo de gráfico personalizáveis no navegador.
- A revisão de transações não exibe mais o UUID bruto da conta: quando não há
  alias ou nome conhecido, mostra `Conta sem nome`.
- A suíte passou a contar `59` testes; o endpoint foi exercitado com dados reais
  da base API-only e a UI foi validada com comparação de períodos e modo rosca.

## Fase 10 — Conciliação com a planilha existente (concluída)

- A tela de análise recebeu seletores próprios de início e fim, sincronizados
  com o período principal da aplicação.
- As folhas de subcategoria da árvore ficam disponíveis mesmo antes de uma
  transação ser selecionada; após a seleção, a compatibilidade continua sendo
  aplicada para orientar os destinos possíveis.
- A revisão usa somente alias, nome da conta ou instituição e nunca mostra o
  UUID bruto. Contas ainda sem nome aparecem como `Conta sem nome`.
- O cadastro de template manual passou a usar um nome informado na própria tela,
  estado de carregamento e mensagens de sucesso ou erro compatíveis com WebKit.
- `POST /api/reconciliation/spreadsheet` recebe um XLSX, reutiliza o parser do
  histórico e compara cada célula mensal com a base canônica de transações.
- A fonte é escolhida de forma exclusiva: `pluggy_api` quando disponível e
  `meu_pluggy` apenas como fallback, sem misturar as duas origens.
- Componentes explícitos de fórmulas são comparados individualmente. Totais
  estáticos usam uma busca limitada de subconjuntos, com limites de candidatos,
  tamanho de combinação e estados para manter o processamento previsível.
- Classificações locais compatíveis aumentam a confiança; classificações que
  contradizem a hierarquia da célula retiram a transação daquele conjunto de
  candidatos. Sugestões da Pluggy não são tratadas como classificação local.
- A tela `Conferir planilha` aceita seleção ou arrastar e soltar, apresenta
  resumo, filtros, nível de confiança, fórmulas, combinações encontradas e
  alternativas ambíguas. A operação é somente leitura.
- A planilha real em `docs-local` foi processada com a base API-only: `153`
  células analisadas, `73` correspondências, `139` transações identificadas e
  nenhuma alteração na base.
- A suíte passou a contar `64` testes e a interface foi validada no navegador
  local sem erros de console.

## Fase 11 — Detalhes, tags e classificação assistida (concluída)

- Os prompts nativos de junção e separação foram removidos. Os dois fluxos usam
  formulários próprios, compatíveis com WebKit, com prévia, total líquido ou
  acumulado, carregamento e mensagens de validação e erro.
- Junções rejeitam itens repetidos, desconsiderados ou já substituídos. Separações
  rejeitam transações indisponíveis ou de valor zero e exigem que a soma feche
  exatamente o valor original.
- A descrição da tabela abre a página detalhada da transação. A página apresenta
  todos os campos normalizados, dados da conta, relações de origem/filhos e o
  payload bruto integral preservado pelo conector da Pluggy.
- Tags são persistidas em `transaction_tags`, sem interferir na identidade ou na
  sincronização da transação. São normalizadas, únicas por transação e limitadas
  a 20 itens de até 40 caracteres.
- A categorização completa pode ser feita na página detalhada e continua validada
  contra o catálogo oficial da aplicação.
- O sugeridor local usa somente classificações manuais e regras pessoais como
  exemplos. Ele pondera descrição, estabelecimento, CNPJ, similaridade de termos,
  categoria Pluggy e tipo de operação, complementados por sinais determinísticos
  do domínio para o início sem histórico.
- Cada sugestão retorna hierarquia válida, confiança, motivos e quantidade de
  exemplos pessoais. Ela aparece na revisão, na fila de categorização e na página
  detalhada, mas nunca é aplicada automaticamente.
- O OpenCode não foi colocado no caminho crítico: ele é um cliente/agente que
  depende de um provedor. Uma futura camada opcional poderá consumir diretamente
  um endpoint local compatível com OpenAI, sem substituir o sugeridor explicável.
- Em validação com a base atual, 108 de 303 transações do período receberam uma
  sugestão em aproximadamente meio segundo. Os fluxos completos foram testados
  em banco isolado e a suíte passou a contar `70` testes.

## Contrato do importador histórico

Cada componente extraído deverá conter:

```text
source_document_id
source_sheet_id
source_sheet_name
source_cell
period
date_precision
expense_category
transaction_category
transaction_subcategory
component_index
amount
formula
effective_cell_value
parse_status
fingerprint
```

Exemplos:

```text
=243+21.7
→ 243.00 e 21.70

=109+23.79+(244/3)
→ 109.00, 23.79 e 81.333333...
```

Fórmulas com referências a outras células ou funções complexas não serão transformadas em transações falsas. Elas serão preservadas com `parse_status=ambiguous` para revisão.

## Contrato de exportação

A exportação da aba `Transacoes` será controlada pela aplicação e incluirá, quando disponíveis:

```text
id
source_key
external_id
data
timestamp_original
descricao
valor
moeda
direcao
conta_id
conta_nome
fonte
tipo
status
categoria_despesa
categoria_transacao
subcategoria_transacao
origem_classificacao
categoria_pluggy
categoria_pluggy_id
metodo_pagamento
tipo_operacao
estabelecimento
parcela
total_parcelas
transacao_pai
exportado_em
atualizado_em
```

Dados sensíveis de pagador, recebedor e documento ficarão atrás de uma opção explícita; o payload bruto completo não será exportado por padrão.

## Critérios de aceite

1. Reabrir a aplicação, sincronizar novamente e exportar novamente não cria duplicatas.
2. A API Pluggy é tentada antes do Meu Pluggy; o fallback não é consultado quando a API conclui com sucesso.
3. `POSTED` aparece como publicado e a data exibida é a data local correta.
4. `E47` da planilha gera duas entradas em janeiro para `Despesas variáveis → Habitação → Cachorro`.
5. A segunda importação da mesma planilha não cria novas entradas.
6. Fórmulas ambíguas aparecem em uma fila explicável, sem serem inventadas como transações.
7. Uma regra criada aparece como sucesso mesmo no Safari/WebKit e não é duplicada ao repetir a operação.
8. A classificação Pluggy continua pendente até uma decisão da usuária ou regra própria.
9. A árvore mostra somente destinos compatíveis e aceita drop nos nós finais.
10. A tela de revisão não permite editar categoria.
11. O botão do Google Sheets mostra resultado real e grava apenas transações tratadas na aba `Transacoes`.
12. Contas UUID são exibidas com alias sem alterar sua identidade interna.

## Estratégia de commits

Cada commit deve conter código, testes e atualização deste documento:

1. `docs: registrar plano persistente de implementação`
2. `feat: ampliar modelo e persistência de configurações`
3. `feat: enriquecer coleta Pluggy e reconciliação de fontes`
4. `feat: interpretar histórico mensal da planilha`
5. `feat: exportar transações tratadas para Google Sheets`
6. `feat: adicionar configurações e aliases de contas`
7. `fix: corrigir criação de regras e revisão de categorias`
8. `feat: adicionar classificação em árvore`
9. `style: padronizar datas e controles da interface`
10. `test: fechar integração e atualizar documentação`

Antes de cada commit, verificar `git diff`, executar os testes relacionados e confirmar que nenhum segredo ou arquivo local de dados foi incluído.
