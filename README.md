# Interpretador Financeiro

Aplicação para importar, sincronizar, revisar e classificar transações financeiras,
exportar para Google Sheets e organizar comprovantes/faturas/notas fiscais.
Python/FastAPI no backend; interface financeira legada e módulo documental React.

**Estado:** modo local utilizável. Migração para backend/worker OCI e PostgreSQL
separado por domínio em andamento. Composição hosted implementada e testada em
isolamento; deployment real, OAuth de servidor e recuperação ainda pendentes.

- [Requisitos, arquitetura, estado e próxima entrega](docs/PROJECT.md)
- [Operação, credenciais e memória de contexto](docs/OPERATIONS.md)
- [Normas para agentes](AGENTS.md)

## Desenvolver e executar

Python 3.11+, Node/npm para o frontend. No macOS, OCR nativo opcional via extra
`ocr-macos`; hosted usa Tesseract português/Poppler no worker Linux.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev,postgres,oci]'
npm --prefix frontend ci
make frontend
cp .env.example .env
# Configurar somente as integrações desejadas; .env é ignorado pelo Git.
.venv/bin/financial-interpreter init
.venv/bin/financial-interpreter init-documents
make run
```

Abra `http://127.0.0.1:8765` ou `/documents/`. Instalações existentes devem fechar o
app antes de migrations. Não altere o caminho do banco documental já povoado sem
usar o fluxo de migração/reconciliação; vazio preserva o SQLite compartilhado legado.

## Verificar e empacotar

```sh
make check                             # testes isolados + TypeScript/Vite
.venv/bin/python scripts/check.py tests/test_web.py
.venv/bin/python -m pip install -e '.[desktop]'
make desktop                           # dist/macos/Financial Interpreter.app
```

O build macOS compila o frontend e reutiliza os caminhos de dados locais existentes.
Um atalho na raiz preserva o caminho antigo do app já construído. O build seguinte
atualiza o destino em `dist/macos`. Testes não devem abrir a base ou os PDFs pessoais.

## Estrutura

```text
src/financial_interpreter/
  api/             aplicação HTTP, contratos, serialização e rotas
  entrypoints/     CLI e aplicativo desktop
  bootstrap/       composição local e hospedada
  modules/         modelos, regras e casos de uso financeiros/documentais
  infrastructure/  SQLite/PostgreSQL, filas, armazenamento e cofres
  connectors/      Pluggy, Google, leitura/OCR
  resources/       catálogo financeiro incluído no pacote
  static/          UI financeira e build da UI documental
frontend/src/
  app/ auth/ documents/ shared/
scripts/           verificação isolada e transferência segura de segredos
packaging/         build desktop
config/            credenciais locais ignoradas (sem catálogo de runtime)
docs/              PROJECT e OPERATIONS; planos antigos em archive/
dist/ .cache/      artefatos e caches ignorados
```

`data/`, `backups/` e `docs-local/` são privados/ignorados e mantêm os caminhos atuais.
Originais documentais ficam no Drive quando conectado; estado operacional vai para
PostgreSQL. Sem IA externa por padrão. Não executar reorganização histórica sem
inventário, prévia e aprovação explícita do lote.
