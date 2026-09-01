# Interpretador Financeiro

## 1. Visão geral

Aplicação pessoal para consolidar informações financeiras de diferentes instituições, interpretar transações, permitir ajustes manuais e registrar os dados tratados diretamente na aba `Transacoes` do Google Sheets da usuária.

O sistema deve automatizar a coleta e o tratamento tanto quanto possível, mas preservar a possibilidade de revisão humana antes de qualquer exportação.

## 2. Objetivo

Substituir o cadastro manual de compras e movimentações por um fluxo no qual a usuária:

1. abre a aplicação e visualiza seus dados financeiros atualizados;
2. gera os lançamentos de um período;
3. revisa e ajusta as transações;
4. junta, separa, classifica ou exclui lançamentos;
5. envia os dados aprovados diretamente para sua planilha financeira no Google Sheets sem duplicidades.

## 3. Escopo inicial

### Incluído

- Sincronização automática com o Meu Pluggy.
- Login automático usando credenciais armazenadas no Keychain do macOS.
- Reutilização de sessão autenticada quando possível.
- Atualização direta de uma planilha do Google Sheets.
- Autorização do Google Sheets via OAuth, com renovação automática da sessão.
- Visualização de saldos, compras no cartão e investimentos.
- Importação de CSV, XLSX e PDF como fontes alternativas.
- Normalização de transações em um modelo único.
- Identificação de transações entre contas próprias.
- Deduplicação e identificação de transações já exportadas.
- Classificação automática por regras configuráveis.
- Classificação e edição manual.
- Junção de transações.
- Separação de transações.
- Exclusão lógica de transações.
- Pré-visualização antes da exportação.
- Escrita e atualização da aba `Transacoes` de um Google Sheets.
- Criação da aba `Transacoes` quando ela não existir.

### Fora do escopo inicial

- Realização de pagamentos ou transferências.
- Alteração de dados nas instituições financeiras.
- Compartilhamento dos dados com terceiros.
- Aplicação hospedada em servidor externo.
- Classificação automática totalmente baseada em inteligência artificial.
- Sincronização garantidamente em tempo real com os bancos.

## 4. Fluxo principal da usuária

```text
Abrir aplicação
      ↓
Sincronizar dados automaticamente
      ↓
Visualizar situação financeira atual
      ↓
Gerar dados para planilha
      ↓
Selecionar período
      ↓
Revisar transações
      ↓
Juntar, separar, classificar ou excluir
      ↓
Atualizar a aba Transacoes do Google Sheets
```

## 5. Requisitos funcionais

### RF-01 — Abertura e sincronização

Ao abrir a aplicação, o sistema deve iniciar uma sincronização automática e informar:

- estado da sincronização;
- data e hora da última sincronização bem-sucedida;
- eventual erro de conexão;
- necessidade de autenticação;
- quantidade de transações novas ou alteradas.

O sistema deve exibir os últimos dados disponíveis enquanto uma nova sincronização estiver em andamento.

### RF-02 — Integração e autenticação do Pluggy

Quando houver credenciais da API oficial, o sistema deve priorizar a API do
Pluggy para a sincronização. O sistema deve:

- autenticar na API usando `PLUGGY_CLIENT_ID` e `PLUGGY_CLIENT_SECRET`;
- consultar as conexões configuradas em `PLUGGY_ITEM_IDS`;
- consultar contas e transações bancárias e de cartão;
- percorrer a paginação por cursor até concluir cada conta;
- renovar a chave de API em cada sincronização, sem armazená-la no disco;
- usar o ID externo da API para tornar a sincronização idempotente.
- converter timestamps ISO para `America/Sao_Paulo` antes de comparar datas;
- tentar o conector Playwright somente se a coleta pela API falhar.

Como fallback, quando a API não estiver configurada, o sistema deve:

- armazenar o e-mail do Meu Pluggy no Keychain do macOS;
- não salvar credenciais ou links de acesso em código, banco de dados, logs ou arquivo de configuração;
- reutilizar uma sessão autenticada sempre que possível;
- solicitar o código de acesso automaticamente quando a sessão expirar;
- informar claramente quando houver MFA, CAPTCHA ou outro desafio que exija intervenção;
- permitir que a usuária solicite uma nova sincronização manualmente.

A sincronização deve ocorrer localmente. Nenhuma credencial deve ser enviada para um backend próprio ou serviço de terceiros. A primeira confirmação do código de acesso é uma exceção interativa inevitável do provedor; depois dela, a aplicação não deve exigir login em condições normais.

#### Fluxo técnico da primeira autenticação

Como o Meu Pluggy pode utilizar login social, login por código ou e-mail seguido de senha, a aplicação terá um comando de configuração executado uma única vez:

```text
financial-interpreter setup-meu-pluggy
```

Esse comando abre um Chromium visível com um perfil dedicado e permite concluir o login por código. O código é solicitado no terminal e não é persistido. A sessão fica no perfil local; nenhum cookie ou token é exportado. Login social só deve ser usado em um navegador normal conectado via CDP, pois o Google bloqueia navegadores controlados por automação. Após essa etapa, a sincronização normal usa o perfil em modo headless e não solicita login novamente enquanto a sessão permanecer válida.

### RF-02.1 — Autenticação do Google Sheets

O sistema deve permitir que a usuária autorize uma única vez o acesso à planilha escolhida no Google Sheets.

O sistema deve:

- utilizar OAuth para autorização;
- solicitar somente os escopos necessários para ler e editar a planilha selecionada;
- armazenar o token de renovação no Keychain do macOS;
- renovar o acesso automaticamente quando possível;
- não pedir autorização novamente a cada atualização;
- informar quando a autorização tiver sido revogada ou expirada;
- permitir selecionar a planilha e a aba de destino.

O aplicativo deve escrever somente na aba `Transacoes`, preservando as demais abas, fórmulas, estilos e conteúdos da planilha.

### RF-03 — Painel inicial

O painel inicial deve apresentar, quando disponíveis:

- saldo por conta;
- total de cartões e faturas;
- investimentos e valores consolidados;
- instituições conectadas;
- data de atualização de cada fonte.

Os valores devem ser tratados como dados sincronizados, exibindo a data da última atualização. A aplicação não deve afirmar que os valores estão em tempo real quando a fonte não garantir essa atualização.

### RF-04 — Geração de dados para planilha

A usuária deve poder selecionar:

- data inicial;
- data final;
- contas ou instituições, opcionalmente;
- tipos de movimentação, opcionalmente.

Ao gerar os dados, o sistema deve apresentar uma prévia com o estado de cada transação:

- nova;
- já registrada na planilha;
- alterada;
- aguardando revisão;
- excluída;
- transferência interna;
- consolidada;
- dividida.

Quando houver um Google Sheets conectado, a comparação com lançamentos anteriores deve ser feita usando o conteúdo da aba `Transacoes` e o registro local de exportações.

### RF-05 — Normalização

Todas as fontes devem ser convertidas para um modelo financeiro comum contendo, no mínimo:

- identificador interno;
- fonte da informação;
- instituição;
- conta ou cartão;
- identificador externo, quando existir;
- data da transação;
- data da compra, quando existir;
- descrição original;
- descrição normalizada;
- comerciante;
- valor;
- moeda;
- direção: débito ou crédito;
- tipo da movimentação;
- categoria;
- observação;
- status de revisão;
- status de exportação;
- referência para transação agrupadora, quando aplicável.

Valores monetários devem ser armazenados em centavos ou em um tipo decimal exato, nunca como `float`.

### RF-06 — Deduplicação

O sistema deve evitar a criação de duplicidades quando:

- a mesma sincronização for processada mais de uma vez;
- o botão de exportação for pressionado novamente;
- uma transação aparecer em mais de uma fonte;
- uma transação externa sofrer pequena alteração de descrição.

O identificador externo da fonte deve ser utilizado quando confiável. Quando não existir, o sistema deve criar uma impressão digital baseada em conta, data, valor, descrição normalizada e outros campos disponíveis.

### RF-07 — Transferências entre contas próprias

O sistema deve permitir marcar contas como pertencentes à usuária e tentar identificar transferências internas considerando:

- conta de origem e destino;
- valores opostos;
- mesma moeda;
- proximidade das datas;
- descrições de PIX, TED, transferência ou pagamento de fatura.

As movimentações originais devem ser preservadas, mas não devem entrar como despesa ou receita operacional quando forem reconhecidas como transferência interna.

Pagamento de fatura de cartão deve ser tratado como transferência interna, enquanto as compras individuais do cartão continuam sendo despesas.

Na relação da aplicação, pagamentos de fatura e transações cuja descrição contenha “Sofia Rodrigues Ferreira” devem permanecer visíveis, receber automaticamente a categoria “Autotransferência” e ficar fora da exportação operacional para a planilha. Uma classificação manual posterior deve ser preservada nas sincronizações seguintes.

### RF-08 — Junção de transações

A usuária deve poder selecionar várias transações e criar uma transação consolidada.

Exemplo:

```text
Pizza                  - R$ 120,00
Reembolso recebido      + R$  20,00
Reembolso recebido      + R$  20,00
Reembolso recebido      + R$  20,00
-----------------------------------
Custo consolidado       - R$  60,00
```

O sistema deve:

- preservar os lançamentos originais;
- criar uma transação agrupadora;
- calcular o valor líquido;
- permitir definir descrição e categoria;
- impedir a exportação duplicada dos itens originais;
- exportar apenas a transação consolidada.

### RF-09 — Separação de transações

A usuária deve poder dividir uma transação em várias partes.

Exemplo:

```text
Pagamento ao landlord    - R$ 1.200,00
Aluguel                  - R$   900,00
Água                     - R$   150,00
Gás                      - R$   150,00
```

O sistema deve exigir que a soma das partes seja igual ao valor original, salvo se a usuária confirmar explicitamente uma diferença de conciliação.

A transação original deve permanecer armazenada, mas somente as partes devem ser exportadas.

### RF-10 — Classificação

Somente classificações manuais ou produzidas por regras da usuária são definitivas. Categorias recebidas da Pluggy ou de outra fonte são armazenadas separadamente e exibidas apenas como sugestão.

A classificação manual ocorre em três etapas independentes:

1. distribuir as transações entre as categorias de transação;
2. escolher a categoria de despesa somente quando a categoria de transação existir em mais de uma categoria de despesa;
3. escolher a subcategoria, visualizando uma categoria de despesa por vez.

Na segunda etapa, durante o arraste de uma transação, somente categorias de despesa compatíveis devem aceitar o lançamento. Transações com uma única categoria de despesa possível pulam essa etapa automaticamente.

O sistema deve classificar automaticamente as transações por regras configuráveis, considerando inicialmente:

- nome ou descrição exatamente igual ao texto informado;
- nome ou descrição contendo o texto informado;
- nome ou descrição começando com o texto informado;
- nome ou descrição terminando com o texto informado.

E, quando disponíveis futuramente:

- comerciante;
- CNPJ;
- instituição;
- tipo de conta;
- categoria anterior;
- recorrência.

A regra deve apontar para uma combinação válida de categoria de transação, categoria de despesa e subcategoria. Ela deve ser aplicada a transações novas e existentes, não pode sobrescrever uma classificação manual e, quando aplicada, retira a transação das filas manuais.

### RF-11 — Exclusão

A usuária deve poder excluir uma transação da exportação sem apagar imediatamente seu registro bruto.

A exclusão deve ser lógica, permitindo desfazer a ação e preservando o histórico para auditoria.

### RF-12 — Atualização do Google Sheets

Antes da exportação, o sistema deve mostrar um resumo contendo:

- número de linhas novas;
- número de linhas já exportadas;
- número de linhas alteradas;
- número de linhas excluídas;
- valor total de débitos;
- valor total de créditos;
- valor total de transferências internas;
- quantidade de itens pendentes de revisão.

O sistema só deve permitir a atualização final quando não houver erro estrutural e deve evitar inserir a mesma transação duas vezes na aba `Transacoes`.

O envio deve ser feito diretamente pela API do Google Sheets, sem exigir download, edição manual ou novo upload do arquivo.

O sistema deve:

- localizar a planilha e a aba de destino configuradas;
- criar a aba `Transacoes` se ela não existir;
- adicionar somente registros novos;
- atualizar registros previamente exportados quando houver alteração confirmada;
- não alterar outras abas da planilha;
- preservar os cabeçalhos e o formato existente quando possível;
- repetir a operação com segurança em caso de falha de rede;
- confirmar a quantidade de linhas incluídas e atualizadas.

Após a exportação, deve registrar:

- data e hora;
- período exportado;
- planilha e aba utilizadas;
- transações incluídas;
- versão dos dados exportados.

### RF-13 — Estrutura da aba `Transacoes`

A aplicação deve trabalhar com uma estrutura de colunas configurável, mas deverá suportar no mínimo:

- identificador interno;
- identificador da fonte;
- data;
- instituição;
- conta ou cartão;
- descrição;
- categoria;
- tipo de movimentação;
- valor;
- moeda;
- observação;
- status;
- data da sincronização;
- data da última atualização no Sheets.

Os nomes e a ordem das colunas devem ser configuráveis para acompanhar a planilha da usuária.

### RF-14 — Lançamentos manuais

A aplicação deve disponibilizar uma aba de entrada manual para fontes que não
forem expostas pelas integrações automáticas, como o cartão benefício PicPay.

O formulário deve permitir informar:

- data;
- tipo, como despesa ou receita/crédito;
- valor;
- conta ou cartão de origem;
- descrição.

O lançamento deve ser salvo com `source=manual`, permanecer disponível na lista
de revisão, passar pelas regras configuradas e seguir o mesmo fluxo de classificação, exclusão, junção, separação
e exportação dos demais registros. Repetir exatamente o mesmo lançamento manual
não deve criar duplicidade.

## 6. Requisitos não funcionais

### RNF-01 — Privacidade

- A aplicação deve funcionar localmente.
- Senhas e sessões devem ser armazenadas no Keychain ou em armazenamento local protegido.
- Nenhum dado financeiro deve aparecer em logs comuns.
- Backups devem ser tratados como dados sensíveis.
- A aplicação não deve enviar dados financeiros para serviços externos sem autorização explícita.

### RNF-02 — Segurança

- Credenciais nunca devem ser commitadas no Git.
- A sessão autenticada deve ser separada da sessão pessoal principal do navegador, quando possível.
- O sistema deve detectar sessão expirada e não falhar silenciosamente.
- MFA e CAPTCHA não devem ser contornados.

### RNF-03 — Confiabilidade

- A sincronização deve ser repetível sem gerar duplicidade.
- Uma falha de sincronização não deve apagar dados já processados.
- Dados brutos devem ser preservados antes da normalização.
- Cada etapa deve informar seu estado à usuária.
- A exportação deve poder ser reexecutada com segurança.

### RNF-04 — Rastreabilidade

Cada lançamento exportado deve poder ser relacionado à sua origem, às regras aplicadas e às alterações manuais feitas pela usuária.

## 7. Fontes de dados

### Fonte principal: Meu Pluggy

O Meu Pluggy será tratado como fonte de leitura. De acordo com a verificação realizada, ele disponibiliza as informações necessárias para as instituições usadas pela usuária, com exceção das informações do Bradesco.

Como não há API pública disponível para o uso pessoal considerado neste projeto, a primeira integração deverá utilizar automação autenticada localmente, com sessão persistente e login automático via Keychain.

Essa integração deve ser isolada para que possa ser substituída por uma API oficial no futuro, sem alterar o restante da aplicação.

### Fonte especial: Bradesco Cartões

O Bradesco será integrado inicialmente por meio de arquivos PDF colocados na pasta `docs-local`.

O exemplo fornecido contém três páginas. O parser deve extrair somente os lançamentos da tabela de transações, identificada pelos campos de data, descrição e valor. Resumos da fatura, limites, opções de parcelamento, encargos e totais não devem ser interpretados como transações.

O parser deve preservar o PDF original e registrar o nome do arquivo, período identificado e página de origem de cada lançamento.

### Planilha de referência

O arquivo `docs-local/PlanilhadeControleFinanceiro2026.xlsx` contém abas de listas, salário, vencimento de CDBs, crescimento de investimentos e testes. Não foi identificada uma aba `Transacoes` no arquivo de exemplo.

Por isso, a integração com o Google Sheets deve criar a aba `Transacoes` quando necessário, sem interferir nas abas existentes. A estrutura exata das colunas deve ser definida antes da primeira atualização real.

### Fontes alternativas

O sistema deverá prever adaptadores para:

- CSV;
- XLSX;
- PDF com texto;
- PDF escaneado com OCR.

Cada instituição pode possuir um parser próprio, mas todos devem produzir o mesmo modelo normalizado.

## 8. Critérios de aceitação do primeiro MVP

O primeiro MVP será considerado funcional quando conseguir:

1. abrir o Meu Pluggy e sincronizar automaticamente sem login manual em condições normais;
2. mostrar a data da última sincronização;
3. ler transações de um período;
4. identificar transações novas e já exportadas;
5. permitir editar descrições e classificar as transações nas telas próprias de classificação;
6. juntar transações e calcular o valor líquido;
7. separar uma transação em várias categorias;
8. excluir transações da exportação;
9. atualizar diretamente a aba `Transacoes` de um Google Sheets;
10. executar a atualização novamente sem duplicar os lançamentos;
11. preservar os dados originais e o histórico das alterações.

## 9. Decisões consolidadas e pendências residuais

As decisões de produto e o contrato técnico já implementados são:

- a planilha configurada é identificada pelo ID salvo nas configurações, e a aba de destino é `Transacoes`;
- o cabeçalho da aba é controlado pelo conector, preservando colunas adicionais e todas as outras abas;
- a aplicação tenta a API oficial do Pluggy antes do fallback Meu Pluggy;
- a classificação automática da Pluggy é apenas sugestão; regras da usuária e decisões manuais são autoritativas;
- a revisão não edita categorias diretamente: a classificação acontece em três etapas, com visualização padrão ou árvore;
- pagamentos de fatura e transferências próprias ficam visíveis para auditoria, mas são classificados como autotransferências e não são exportados como despesas;
- a idempotência usa identificadores estáveis de origem e hash de conteúdo, inclusive nas importações repetidas;
- a autenticação, os tokens e os overrides locais seguem a precedência interface > `.env` > padrão, com segredos no Keychain quando disponível.

Permanecem como evoluções opcionais, sem bloquear o MVP já implementado:

- exportação XLSX de contingência;
- agendamento periódico enquanto a aplicação estiver aberta;
- melhorias específicas para fluxos de MFA ou nova autorização do Meu Pluggy.

## 10. Ordem recomendada de implementação

1. Definir as colunas da aba `Transacoes`.
2. Criar o modelo interno de transações.
3. Implementar uma fonte de teste com dados fictícios.
4. Implementar revisão, classificação, junção, separação e exclusão.
5. Implementar atualização idempotente do Google Sheets.
6. Implementar a sincronização do Meu Pluggy.
7. Implementar o parser do PDF do Bradesco.
8. Adicionar CSV e XLSX como fontes alternativas.
9. Adicionar regras de classificação aprendidas com as decisões manuais.

## 11. Princípio central

A aplicação deve automatizar a coleta e preparar os dados, mas a usuária deve manter controle sobre o que será considerado uma despesa, receita, transferência, agrupamento ou divisão antes que qualquer informação seja registrada definitivamente na planilha.

## 12. Desenho técnico da sincronização com o Meu Pluggy

### 12.1 — Estratégia de sessão

A integração será executada localmente por Playwright, utilizando Chromium e um perfil persistente exclusivo da aplicação.

O perfil persistente será usado para reaproveitar cookies e demais dados de sessão entre execuções. Esse diretório deve ser tratado como segredo, incluído no `.gitignore` e mantido fora de sincronizações ou backups não protegidos.

A aplicação não deve extrair, copiar ou persistir tokens internos da página. O Playwright deve operar por meio do contexto autenticado e das telas necessárias.

### 12.2 — Fluxo de autenticação automática

Ao iniciar uma sincronização:

1. iniciar o navegador headless com o perfil exclusivo;
2. abrir `https://meu.pluggy.ai/overview`;
3. verificar se a sessão autenticada ainda está válida;
4. se estiver válida, prosseguir para a coleta;
5. se estiver expirada, recuperar o e-mail e a senha do Keychain do macOS;
6. preencher o formulário de login automaticamente;
7. confirmar que o painel autenticado foi carregado;
8. persistir a nova sessão no perfil;
9. iniciar a coleta das fontes disponíveis.

O sistema deve usar os seguintes estados:

```text
SESSION_UNKNOWN → AUTHENTICATING → AUTHENTICATED → COLLECTING → SYNCHRONIZED
                                      ↓
                           CHALLENGE_REQUIRED
                                      ↓
                                  FAILED
```

MFA, CAPTCHA, aprovação no celular ou alteração que exija uma decisão da usuária não devem ser contornados. Nesses casos, a sincronização deve ser interrompida com uma mensagem clara e sem apagar a última sincronização válida.

### 12.3 — Modo headless

O modo headless será o padrão para que a sincronização ocorra sem abrir uma janela visível. A aplicação poderá iniciar uma execução visual de diagnóstico somente quando:

- o login automático falhar;
- surgir um desafio de autenticação;
- o layout esperado não for encontrado;
- a usuária solicitar diagnóstico.

A execução visual não deve enviar, compartilhar ou alterar dados financeiros. Ela servirá apenas para concluir uma autenticação necessária ou investigar uma mudança na interface.

### 12.4 — Coleta das informações

Os coletores devem ser separados por área funcional:

- overview e saldos;
- fluxo e transações;
- cartões e compras;
- investimentos;
- conexões e status das instituições.

Cada coletor deve:

- navegar somente para as telas necessárias;
- preferir seletores semânticos e atributos estáveis;
- aguardar explicitamente o conteúdo carregar;
- extrair os dados para um formato bruto versionado;
- informar a quantidade de registros coletados;
- falhar se os campos obrigatórios desaparecerem;
- nunca substituir dados válidos por uma coleta vazia sem confirmação.

### 12.5 — Validação e idempotência

Antes de salvar uma sincronização, o sistema deve validar:

- existência de conta ou cartão de origem;
- datas válidas;
- valores numéricos válidos;
- moeda identificada;
- quantidade de registros compatível com a tela;
- ausência de duplicidade dentro da coleta;
- totais quando a fonte os disponibilizar.

Os dados brutos devem ser salvos antes da normalização. Uma nova sincronização do mesmo período deve atualizar registros existentes, e não criar cópias.

### 12.6 — Retry e observabilidade

Erros transitórios de rede ou carregamento devem ser repetidos com limite e espera progressiva. Erros de autenticação, alteração de layout e coleta vazia devem interromper a execução para revisão.

Cada execução deve registrar somente metadados operacionais:

- início e fim;
- fonte e área coletada;
- estado final;
- quantidade de registros;
- duração;
- código do erro, quando houver.

Descrições de transações, valores, números de conta e tokens não devem aparecer nos logs.

### 12.7 — Isolamento do conector

O conector Playwright deve implementar uma interface de fonte de dados. O restante do sistema não deve conhecer detalhes de URLs, seletores, login ou navegador. Isso permitirá substituir o scraping por uma API oficial no futuro sem alterar a normalização, a revisão ou a exportação.

### 12.8 — Testes do conector

O conector deve possuir fixtures anonimizadas das telas e testes para:

- sessão válida;
- sessão expirada;
- login bem-sucedido;
- MFA ou CAPTCHA;
- layout alterado;
- coleta vazia;
- duplicidade;
- falha de rede;
- totais divergentes.

Os testes não devem usar a conta financeira real.

## 13. Desenho técnico da atualização do Google Sheets

### 13.1 — Autorização

A autorização do Google Sheets será feita uma única vez por OAuth em uma aplicação local. O token de renovação será armazenado no Keychain do macOS. A aplicação deve renovar o acesso automaticamente e solicitar nova autorização somente quando necessário.

### 13.2 — Atualização da aba `Transacoes`

O conector deve:

1. localizar a planilha configurada;
2. verificar se a aba `Transacoes` existe;
3. criá-la caso necessário;
4. ler os identificadores já registrados;
5. montar somente as linhas novas ou alteradas;
6. enviar as alterações em lote;
7. confirmar o resultado;
8. salvar localmente o histórico da operação.

Em caso de falha no meio do envio, uma nova tentativa deve consultar novamente a aba antes de escrever, evitando duplicidades.

O conector deve alterar somente a aba `Transacoes` e nunca sobrescrever as demais abas da planilha.

## 14. Interface inicial

A primeira interface deve ser uma aplicação local acessível pelo navegador.

### 14.1 — Painel

O painel deve conter:

- status da conexão com o Meu Pluggy;
- botão `Sincronizar agora`;
- botão `Importar Bradesco`;
- quantidade de transações carregadas;
- quantidade aguardando revisão;
- quantidade pronta para o Google Sheets;
- data inicial e final do período;
- botão `Gerar dados`;
- botão `Atualizar Google Sheets`.

O período inicial sugerido deve cobrir os últimos 90 dias, podendo ser alterado pela usuária.

### 14.2 — Tabela de revisão

Cada linha deve mostrar:

- seleção;
- data;
- descrição;
- conta ou cartão;
- caminho de classificação somente leitura;
- valor;
- status;
- ação de exclusão.

Com uma ou mais linhas selecionadas, a interface deve habilitar as ações compatíveis:

- `Juntar`, para duas ou mais transações;
- `Separar`, para uma única transação;
- `Limpar seleção`.

As mensagens de sucesso, erro, sincronização, autenticação necessária e exportação devem aparecer na própria interface.

### 14.3 — Entrada manual

A interface deve oferecer a aba `Lançamento manual`, sem exigir uma nova tela ou
uma nova autenticação. Depois do envio bem-sucedido, o lançamento deve aparecer
na aba de revisão com a origem `manual`.
