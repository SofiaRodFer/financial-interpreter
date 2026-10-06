# Interpretador Financeiro

> Uma aplicação local para reunir, tratar, classificar e analisar transações financeiras antes de enviá-las à sua planilha no Google Sheets.

O Interpretador Financeiro reduz o trabalho manual de importar extratos e preencher planilhas. Ele usa a API oficial da Pluggy como fonte principal, normaliza transações de diferentes origens, oferece uma etapa de revisão humana e mantém os dados em uma base SQLite local.

## O que a aplicação faz

| Área | Recursos |
| --- | --- |
| Sincronização | API oficial da Pluggy como prioridade; Meu Pluggy via Playwright apenas como fallback. |
| Importação | PDFs de fatura do Bradesco, inclusive protegidos por senha, e extratos CSV. Reprocessamentos são idempotentes. |
| Documentos | Acervo local de PDFs, fotos e XML fiscal, com leitura/OCR local, revisão e regras por exemplo. Contas podem ter perfis locais por rótulo; sugestões exigem revisão. O Google Drive ainda não está conectado. |
| Revisão | Busca por descrição, filtros de período, ordenação, desconsideração, junção e separação de transações. |
| Classificação | Fluxo guiado, visualização em árvore, regras pessoais, sugestões locais explicáveis e tags. |
| Regras | Busca, edição e múltiplas condições alternativas: basta uma condição corresponder para a regra ser aplicada. |
| Lançamentos manuais | Inclusão de fontes sem integração, como cartão-benefício, com templates reutilizáveis. |
| Análise | Totais, gráficos, ranking de categorias, transações ofensoras, planejamento e comparação de períodos. |
| Planilha | Prévia, conciliação com uma planilha histórica e exportação idempotente para a aba `Transacoes` do Google Sheets. |

A sincronização identifica as linhas pelo ID: transações já exportadas são atualizadas quando mudam, e transações novas são acrescentadas sem duplicação. Ao juntar lançamentos, a data e o horário da transação mais antiga são preservados; junções antigas com horário ausente são reparadas com backup automático do banco local.

Na aba `Transacoes`, `data` é uma data real da planilha (exibida como `dd/mm/aaaa`), e `timestamp_original` mantém o horário de origem. A coluna `desconsiderada` permite excluir registros ignorados dos cálculos, inclusive originais que foram juntados ou separados depois de uma exportação. Esses registros já exportados são atualizados; novos registros sem classificação ou desconsiderados não são acrescentados. A prévia usa a mesma preparação da sincronização, incluindo os aliases das contas.

## Como os dados são tratados

```text
Pluggy API / Meu Pluggy / PDF / CSV / manual
                  ↓
         normalização e deduplicação
                  ↓
      revisão, regras e classificação pessoal
                  ↓
     análise, conciliação e Google Sheets
```

- A API da Pluggy é a fonte canônica. O coletor com Playwright só é usado se a API não puder ser consultada.
- Transações equivalentes são conciliadas para evitar cópias por diferença de fuso horário ou origem.
- Pagamentos de fatura e transferências para a própria usuária são desconsiderados por padrão.
- Autotransferências continuam visíveis e recebem a classificação `Autotransferências › Autotransferências › Autotransferência`.
- A classificação pessoal e as regras da usuária têm precedência sobre sugestões externas da Pluggy.
- Nas faturas Bradesco, a data de lançamento de uma parcela é a data original da compra mais o número da parcela em meses: `05/06`, parcela `03/05`, entra em `05/09`. A primeira parcela soma um mês. A data original fica em `data_compra`, junto do número e do total de parcelas; em meses menores, usa-se o último dia válido.
- Para corrigir faturas Bradesco já importadas, envie novamente o mesmo PDF em **Importar dados**. O app salva um backup antes das atualizações e mantém IDs, classificações, tags, desconsiderações e vínculos de transações juntadas/separadas. As datas das derivadas também acompanham a correção. Na próxima sincronização com o Sheets, as linhas existentes são atualizadas pelo mesmo ID, sem duplicação.
- Os dados financeiros ficam no computador: banco SQLite, perfil do navegador e credenciais não são enviados a serviços de IA.

## Requisitos

- macOS (recomendado para o Keychain e o aplicativo independente);
- Python 3.11 ou mais recente;
- uma conta Pluggy com credenciais da API, se quiser sincronização automática;
- credenciais OAuth do Google, se quiser exportar para o Google Sheets.

## Instalação rápida

```bash
git clone https://github.com/SofiaRodFer/financial-interpreter.git
cd financial-interpreter

python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev,ocr-macos]'
playwright install chromium

cd frontend
npm ci
npm run build
cd ..

cp .env.example .env
financial-interpreter init
financial-interpreter init-documents
```

`init-documents` é separado da inicialização financeira: feche o app antes de executá-lo. Ele faz backup do SQLite existente e acrescenta somente as tabelas documentais.

Para instalações novas ou depois de uma migração documental validada, `FINANCIAL_DOCUMENT_DATABASE_PATH` pode apontar o domínio documental para outro SQLite. Vazio, mantém o caminho compartilhado legado para não ocultar documentos já registrados; não altere essa variável em uma instalação existente antes de migrar e reconciliar as tabelas documentais.

Abra o arquivo `.env` e preencha somente as integrações que pretende usar. O arquivo é ignorado pelo Git.

## Executar a aplicação web

```bash
source .venv/bin/activate
uvicorn financial_interpreter.web:app --reload --port 8765
```

Depois, abra [http://127.0.0.1:8765](http://127.0.0.1:8765).

## Usar como aplicativo do macOS

Para abrir em uma janela própria e adicionar à Dock:

```bash
source .venv/bin/activate
python -m pip install -e '.[desktop]'
./packaging/build-macos.sh
```

O comando cria `Financial Interpreter.app` na raiz do projeto. Arraste-o para a Dock. O aplicativo continua usando o banco, o `.env` e o Keychain locais.

A interface nova de documentos é compilada a partir de `frontend/` durante o build do app. Node.js/npm são necessários na máquina de desenvolvimento/build, não na máquina que executa o aplicativo empacotado. O extra `ocr-macos` instala a ponte local para o framework Vision; o build desktop também a inclui automaticamente no macOS.

Cada abertura do aplicativo usa um servidor local isolado, para não reutilizar um servidor de desenvolvimento antigo. A porta fixa `FINANCIAL_INTERPRETER_PORT` é reservada para uso explícito em desenvolvimento.

Em **Configurações → Backup do banco local**, use **Fazer backup agora** para salvar uma cópia SQLite íntegra no computador. No modo de desenvolvimento, os arquivos ficam em `backups/`, pasta ignorada pelo Git; no app instalado, ficam ao lado do banco em `Application Support/Financial Interpreter/backups/`.

## Configuração

### Pluggy API — recomendada

No Pluggy Dashboard, informe as credenciais e os IDs dos seus `Items` no `.env`:

```dotenv
PLUGGY_API_URL=https://api.pluggy.ai
PLUGGY_CLIENT_ID=
PLUGGY_CLIENT_SECRET=
PLUGGY_ITEM_IDS=item-1,item-2
```

`PLUGGY_ITEM_IDS` deve conter os IDs das conexões, não os IDs das contas. Com esses valores, a aplicação sincroniza ao abrir e pelo botão **Sincronizar agora**.

### Meu Pluggy — somente fallback

Se a API estiver indisponível ou ainda não estiver configurada, a aplicação pode reutilizar uma sessão persistente do Meu Pluggy.

```dotenv
MEU_PLUGGY_EMAIL=
MEU_PLUGGY_PASSWORD=
MEU_PLUGGY_LOGIN_METHOD=code
PLAYWRIGHT_USER_DATA_DIR=data/playwright/meu-pluggy
PLAYWRIGHT_HEADLESS=true
```

Na primeira vez, configure a sessão em um navegador visível:

```bash
financial-interpreter setup-meu-pluggy
```

Conclua o login e informe o código enviado por e-mail, se solicitado. A senha e a sessão ficam protegidas pelo Keychain/perfil local; o código não é armazenado.

### Google Sheets

1. Salve o arquivo OAuth em `config/google-credentials.json`.
2. Preencha o ID da planilha:

```dotenv
GOOGLE_CREDENTIALS_FILE=config/google-credentials.json
GOOGLE_SHEETS_ID=
GOOGLE_WORKSHEET=Transacoes
```

Na primeira exportação, a aplicação abre a autorização do Google. O token de renovação é guardado no Keychain. A exportação grava somente transações tratadas e evita reenviar a mesma linha.

As integrações e os aliases de contas também podem ser ajustados pela aba **Configurações**. Valores salvos ali têm prioridade sobre o `.env`; segredos continuam mascarados e protegidos.

## Fluxo recomendado

1. Abra a aplicação e sincronize os dados.
2. Na aba **Revisar transações**, defina o período, pesquise por nome e trate exceções.
3. Use **Categorizar** para classificar pendências por categoria, grupo financeiro e subcategoria.
4. Crie regras para descrições recorrentes. Uma regra pode ter várias condições alternativas, por exemplo: `Zaffari` **ou** `Angeloni`.
5. Abra uma transação para ver todos os campos recebidos, adicionar tags, criar uma regra baseada nela ou salvar sua classificação.
6. Use **Análise** para comparar períodos, identificar maiores gastos e planejar o próximo mês.
7. Use **Conferir planilha** para encontrar na base as transações que explicam valores históricos agregados.
8. Revise a prévia e clique em **Atualizar Google Sheets**.

Todas as ações importantes mostram uma notificação de sucesso ou erro no canto inferior da tela.

## Classificações

O catálogo fica em [`config/categories.json`](config/categories.json) e contém os grupos de despesas, receitas e investimentos. Além da estrutura de despesas, a aplicação permite classificar:

- receitas: salário, cashback, bônus/PPR, benefícios, férias/rescisão, proventos e outros;
- investimentos: ações, renda fixa, reserva de emergência e outros;
- autotransferências: categoria de sistema, fora da estrutura tradicional e desconsiderada da exportação.

As sugestões locais aprendem apenas com classificações manuais e regras pessoais. Elas usam sinais como descrição, estabelecimento, CNPJ, categorias anteriores e exemplos semelhantes; são explicáveis e nunca são aplicadas sozinhas.

## Importar arquivos e histórico

Na aba **Importar dados**, arraste PDFs ou CSVs. Para PDFs protegidos, informe a senha no campo da tela; ela é usada somente durante o processamento.

Também é possível usar a linha de comando:

```bash
financial-interpreter import-csv --file caminho/extrato.csv --output /tmp/extrato.json

financial-interpreter import-sheet-history \
  --file docs-local/PlanilhadeControleFinanceiro2026.xlsx \
  --sheet 'Listas de itens' \
  --year 2026 \
  --output /tmp/historico.json
```

O leitor de histórico separa fórmulas aditivas, como `=243+21,7`, em lançamentos individuais. Fórmulas com referências ou funções que não podem ser interpretadas ficam sinalizadas para revisão, em vez de gerar transações inventadas.

## Desenvolvimento e testes

```bash
source .venv/bin/activate
pytest -q
```

O projeto usa FastAPI, SQLite, Playwright, Google API Client e uma interface HTML/CSS/JavaScript sem dependência de framework de front-end.

## Segurança e privacidade

- Nunca versione `.env`, `config/google-credentials.json`, o banco SQLite ou o perfil do Playwright.
- Prefira configurar a Pluggy API. Ela é mais estável e não depende da interface do Meu Pluggy.
- Trate a classificação como uma decisão pessoal: sugestões e regras aceleram a revisão, mas podem ser modificadas a qualquer momento.
