# financial-interpreter

Aplicação local para sincronizar, revisar e preparar lançamentos financeiros para o Google Sheets.

## Estado atual

O primeiro núcleo já está implementado:

- modelo canônico de transações;
- normalização de datas, valores e descrições;
- armazenamento local em SQLite;
- junção e separação de transações;
- exclusão lógica e rastreabilidade por origem;
- contrato de autenticação passwordless pelo Keychain do macOS;
- conector prioritário para a API oficial do Pluggy, com fallback Playwright persistente para o Meu Pluggy;
- conector idempotente para a aba `Transacoes` do Google Sheets;
- importador genérico de extratos CSV com delimitadores, codificações e colunas de débito/crédito comuns;
- importador idempotente de PDFs de fatura do Bradesco;
- classificação local em três etapas, sem tratar categorias da Pluggy como definitivas;
- regras pessoais por nome exato, conteúdo, prefixo ou sufixo;
- lançamentos manuais integrados às regras e ao mesmo fluxo de revisão;
- templates persistidos para lançamentos manuais, com categoria e demais campos fixos reutilizáveis sem salvar o valor;
- painel de análise financeira com rankings, transações ofensoras, evolução mensal,
  projeções de planejamento e comparação de períodos;
- preferências do painel para escolher seções e alternar entre gráficos de barras
  e rosca, salvas localmente no navegador;
- conciliação, em modo de prévia, entre os totais mensais da planilha existente e
  combinações das transações obtidas pela Pluggy;
- página detalhada por transação com todos os campos normalizados, resposta bruta
  da Pluggy, relações de junção/separação, categorização e tags;
- sugestões locais de categoria que aprendem com as decisões manuais e regras,
  sem serviço de IA pago e sem enviar dados financeiros para terceiros.

A UI local já está disponível para revisão e exportação. Quando `PLUGGY_CLIENT_ID`,
`PLUGGY_CLIENT_SECRET` e `PLUGGY_ITEM_IDS` estão preenchidos, a sincronização usa a
API oficial e percorre as contas e transações de todas as conexões informadas. Se
essas variáveis não estiverem disponíveis, o conector Playwright continua sendo o
fallback para a sessão do Meu Pluggy. Mesmo com a API configurada, o Playwright
somente é tentado se a leitura pela API falhar.

Quando a API sincroniza com sucesso, seus registros são a fonte canônica e as
cópias antigas do `meu_pluggy` são removidas da base operacional. Assim, a
aplicação não mistura resultados da API e do Playwright na mesma lista; o
Playwright só alimenta a aplicação quando a API falha.

## Desenvolvimento

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest
financial-interpreter init
```

Na primeira configuração do Meu Pluggy, execute uma vez:

```bash
financial-interpreter setup-meu-pluggy
```

Esse comando abre um Chromium visível e conclui o método definido em `MEU_PLUGGY_LOGIN_METHOD` — por padrão, `code`. Informe o código recebido por e-mail quando solicitado; depois, a UI pode sincronizar em modo headless reutilizando o perfil salvo. O login social pode ser usado somente em um navegador normal conectado via CDP.

Para abrir a UI local:

```bash
source .venv/bin/activate
playwright install chromium
uvicorn financial_interpreter.web:app --reload --port 8765
```

Depois, abra `http://127.0.0.1:8765` no navegador.

### Fluxo de uso

Ao abrir a aplicação, use `Sincronizar agora` para consultar o Pluggy. Na tela
`Importar dados`, PDFs do Bradesco e CSVs podem ser processados novamente sem
duplicar lançamentos. Em seguida, revise o período, classifique as transações
nas três etapas (categoria de transação, categoria de despesa e subcategoria),
confira a prévia e use `Atualizar Google Sheets`. O envio grava somente os
lançamentos tratados na aba `Transacoes`; reabrir, sincronizar ou exportar de
novo é idempotente.

Clique no nome de qualquer transação para abrir seus detalhes. Essa página mostra
os campos normalizados e, em uma seção recolhível, o payload bruto preservado da
Pluggy. Nela também é possível aplicar a hierarquia completa de categoria,
adicionar tags, desconsiderar o lançamento e navegar entre transações resultantes
de uma junção ou separação.

As sugestões locais combinam estabelecimento, CNPJ, descrição, palavras em comum,
categoria original da Pluggy e exemplos já classificados pela usuária. Somente
classificações manuais e regras pessoais servem como rótulos de aprendizado. A
sugestão é explicável, apresenta confiança e nunca é aplicada automaticamente.

Na aba `Análise`, o mesmo período selecionado pode ser explorado por totais,
categorias de despesa, categorias de transação, subcategorias, evolução mensal e
maiores gastos. A opção `Comparar períodos` adiciona um recorte de referência e
mostra as variações. A projeção é uma estimativa baseada no ritmo observado, não
um limite bancário nem uma previsão garantida de renda.

Na aba `Conferir planilha`, envie o arquivo XLSX, informe a aba das categorias e
o ano. A aplicação interpreta as células mensais, compara componentes explícitos
das fórmulas e procura combinações que fechem totais agregados. O resultado
separa correspondências exatas, parciais, ambíguas e não encontradas, informa a
confiança e mostra as transações candidatas. Essa operação é somente leitura:
ela não classifica nem modifica transações automaticamente.

### Configurações

A aba `Configurações` mostra os valores encontrados no `.env` (com segredos
mascarados), permite cadastrar overrides locais e nomear contas ou cartões. Um
override salvo pela interface tem precedência sobre o `.env`; limpar o override
faz a aplicação voltar a usar o ambiente. Tokens OAuth, senhas e códigos de
acesso ficam no Keychain do macOS e não são exibidos em texto aberto. A própria
tela oferece `Testar conexões` e `Reautorizar Google` para diagnosticar ou
renovar a integração sem editar arquivos.

### Aplicativo nativo macOS

Para abrir o interpretador em uma janela própria, sem depender de uma aba do navegador:

```bash
python -m pip install -e '.[desktop]'
./packaging/build-macos.sh
```

Depois, abra `Financial Interpreter.app` na pasta do projeto e arraste o ícone para a Dock. A janela usa o WebKit nativo do macOS, enquanto a API local continua sendo executada pelo FastAPI. O aplicativo procura o `.env` e o banco na pasta do projeto; por isso, mantenha o app nesse local ou configure `FINANCIAL_INTERPRETER_PROJECT_ROOT` antes de abri-lo.

O Google Sheets será configurado quando houver um arquivo OAuth em `config/google-credentials.json` e um `GOOGLE_SHEETS_ID` definido no ambiente. A primeira autorização do Google é feita uma vez; depois o token de renovação fica no Keychain.

O Meu Pluggy pode apresentar login por código ou solicitar senha após o e-mail, dependendo da conta/fluxo exibido. O `.env` local aceita `MEU_PLUGGY_EMAIL` e, se necessário, `MEU_PLUGGY_PASSWORD`; o arquivo está no `.gitignore`. O código nunca é salvo. A primeira autenticação precisa ser concluída no perfil persistente do Chromium; depois a sessão é reutilizada automaticamente.

### API oficial do Pluggy

No Pluggy Dashboard, preencha no `.env`:

```text
PLUGGY_API_URL=https://api.pluggy.ai
PLUGGY_CLIENT_ID=...
PLUGGY_CLIENT_SECRET=...
PLUGGY_ITEM_IDS=id-da-conexao-1,id-da-conexao-2
```

Com essas quatro variáveis, a UI sincroniza automaticamente ao ser aberta e o
botão de sincronização força uma nova leitura. Os IDs em `PLUGGY_ITEM_IDS` são os
IDs das conexões (`Items`) no Dashboard, não os IDs das contas. A API retorna as
transações das contas bancárias e dos cartões; a aplicação normaliza a direção
dos valores, classifica pagamentos de fatura e transferências para a própria
usuária como `Autotransferência` e preserva as edições locais. Timestamps ISO com
fuso são convertidos para `America/Sao_Paulo` antes da comparação de datas.

### Importação de CSV

Para interpretar um extrato CSV pela linha de comando:

```bash
financial-interpreter import-csv --file caminho/para/extrato.csv --output /tmp/extrato.json
```

Também é possível selecionar CSVs na tela `Importar dados`. O importador reconhece
colunas de data, descrição, valor (ou débito/crédito), conta, moeda, direção,
identificador e categoria sugerida. Linhas inválidas ficam em `issues` para
revisão; repetir o mesmo arquivo conserva os mesmos identificadores e não cria
duplicatas.

### Histórico agregado da planilha

O leitor de histórico interpreta as fórmulas aditivas das células mensais e
converte cada parcela em uma entrada individual, preservando a hierarquia de
despesa, categoria de transação e subcategoria. Para um arquivo local:

```bash
financial-interpreter import-sheet-history \
  --file docs-local/PlanilhadeControleFinanceiro2026.xlsx \
  --sheet 'Listas de itens' \
  --year 2026 \
  --output /tmp/historico.json
```

Expressões literais como `=243+21,7` são decompostas com precisão decimal;
referências ou funções não suportadas permanecem ambíguas para revisão, sem
serem transformadas em transações inventadas.
