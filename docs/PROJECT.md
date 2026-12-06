# Projeto: requisitos, arquitetura e fila atual

Atualizado em 2026-12-06. Fonte normativa curta após revisão da implementação.
Histórico detalhado: `archive/2026-10-08/`; seus estados antigos não prevalecem aqui.

## Resultado esperado

Migrar o Interpretador Financeiro completo para API autenticada compartilhada por
desktop/futuro mobile, incorporando organização documental. A usuária confirmou
que o app instalado no computador é a interface principal; web é opcional. O domínio
será o endpoint HTTPS da API, não uma obrigação de usar o navegador. Uso pessoal inicialmente.
Preservar SQLite local durante a transição; nenhum dual-write silencioso.

| Domínio | Requisito de aceite |
| --- | --- |
| Financeiro | Importação CSV/Bradesco, sincronização, classificação/regras, valores monetários, aliases, tags, junções/separações, tombstones e exportações mantêm comportamento. |
| Documentos | PDF/PNG/JPEG/XML → original preservado → leitura/OCR → regra determinística ou revisão → destino escolhido. Sem regra, ambiguidade ou evidência incompleta: Entrada + revisão. |
| Organização | `Documentos/Contas/<conta recorrente>/<ano>/<mês>` pela competência; nunca inferir competência da pasta, upload ou pagamento sem evidência/decisão. |
| Regras | Usuária fornece exemplo, escolhe determinadores/destino, testa e publica versão. Correção humana prevalece. Alterar regra não reorganiza histórico sozinho. |
| Drive | Guarda originais. Operações idempotentes, IDs preservados, raiz autorizada. Testar só na pasta dedicada já compartilhada. Histórico: inventário → prévia → aprovação de lote → execução auditável/reversível quando possível. |
| Notas/vínculos | Leitura estruturada NF-e/NFC-e e NFS-e por leiaute suportado; vínculos fatura/comprovante/transação não geram despesa duplicada nem pagamento fictício. |
| Entrada móvel | UI e canal usam o mesmo backend/recibo. WhatsApp oficial prioritário; Telegram se elegibilidade/configuração/custo não compensarem. |
| Integrações | Pluggy oficial prioritário; Meu Pluggy depende de sessão local e precisa alternativa antes do corte. Sheets permanece destino com OAuth próprio, separado de Drive. |
| Interface | React, styled-components, tema semântico central. Revisão, motivo da pendência, classificação editável, status de processamento e erro individual. |
| Operação | Auth, TLS, privilégio mínimo, segredos em Vault, backup/restauração testados, reconciliação e retorno antes de migrar dados pessoais. |

Limites documentais iniciais: 20 MB/arquivo, 200 páginas PDF, lote UI até 50 arquivos
com concorrência 2; medir no runtime. IA externa é opt-in; OCR padrão é próprio,
Linux/português. Excluídos inicialmente: emissão fiscal, captura SEFAZ, Shared Drives,
exclusão espelhada, sync bidirecional genérica e aprendizagem que publique regras sozinha.

## Arquitetura e localização

- Backend/worker: Python/FastAPI na OCI; PostgreSQL Supabase separado por domínio é
  a preferência. Validar custo/região/conectividade/recuperação antes de provisionar.
  OCI PostgreSQL só substitui essa escolha mediante motivo concreto apresentado.
- PostgreSQL guarda estado financeiro/documental, regras, auditoria, fila e IDs Drive;
  Drive guarda originais; OCI Object Storage é staging privado transitório.
- `src/financial_interpreter/modules/{finance,documents}` contém casos de uso/ports;
  `infrastructure/postgres` e SQLite são adaptadores; `connectors` fala com provedores.
- `bootstrap/local_finance.py`, `bootstrap/local_documents.py` montam o legado local.
  `bootstrap/hosted.py` monta Auth, dois bancos e fábricas documentais via Vault.
  `api/app.py` seleciona o runtime e mantém rotas financeiras ainda a extrair por lote.
- `api/` concentra a aplicação HTTP, modelos/serialização e montagem de rotas.
  `entrypoints/` contém CLI e desktop; `bootstrap/settings.py` contém configuração.
  Modelos/regras financeiros ficam em `modules/finance`; parsers em `connectors`;
  SQLite financeiro e Keychain em `infrastructure`. A raiz contém só init/main.
  `frontend/src/{app,auth,documents,shared}` separa entrada, login, domínio e tema.
- Catálogo e arquivos estáticos são recursos do pacote. `dist/macos` recebe app e
  distribuição; `.cache` recebe caches/build/grafo. Dados locais conservam caminhos.

## Estado verificável e gargalo corrigido

Havia um bloqueio incondicional em `create_app` para hosted. Mesmo testes com
fábricas PostgreSQL montavam `TransactionStore`, Keychain, Drive local e conectores
de sessão. A composição agora é distinta: hosted monta adaptadores explícitos e
exige configuração; não abre recursos locais. Testes verificam esse limite e o
bloqueio de API sem autenticação. Isso remove o bloqueio de código, não prova deploy.

Outro problema: o wheel omitia catálogo e parte da UI financeira. Recursos e build
foram corrigidos. A documentação exigia leitura redundante de oito entradas e repetia
bloqueios; agora a fila abaixo governa o trabalho. Credenciais de produção não devem
bloquear composição e testes sintéticos independentes.

| Área | Estado / limite |
| --- | --- |
| Local financeiro/documental | Implementado; regressão isolada deve permanecer verde. Nenhuma base pessoal foi aberta nesta revisão. |
| API hospedada | Composição implementada com dois bancos, Auth, intake, consulta/revisão, destinos, grupos e planos Drive. API privada executada na OCI por digest: healthz 200 e requisição financeira sem login 401. Compose implantado: API healthy e dois workers iniciados; 15 minutos sem reinícios/OOM; fluxo autenticado e carga ativa ainda não comprovados. |
| PostgreSQL | Adaptadores e migrations documentos v1–v8 / financeiro v1–v3. Históricos dos dois projetos conferidos via API oficial com PAT restrito; versões e checksums atuais, sem DDL. |
| OCR/worker | OCR português de uma página sintética executado no Linux OCI em container de 256 MiB; fila/worker completo e reinício/retry ainda pendentes. |
| Credenciais | Leitor/escritor Vault, suporte SDK a identidade de instância e perfil local explícito, transferência segura para dotenv. PAT de banco restrito criado sem expiração por pedido da usuária e verificado; acesso à Vault provado pelo Cloud Shell. Instância criada; Run Command e administração Docker autorizada provados na VM substituta. Acesso à Vault e autenticação GHCR pela identidade da VM comprovados; referências financeira/documental separadas e permissões restritas aplicadas. |
| UI/Auth/Google | Sidebar React compartilhada entre Financeiro local e Documentos, colapsável, com navegação contextual. Desktop local inicializa automaticamente o schema documental com backup e migrações transacionais idempotentes; CLI/servidor de desenvolvimento mantêm inicialização explícita. Filtros financeiros recolhidos e ações de seleção contextuais. Login real no desktop remoto confirmado pela usuária; HTTPS e bloqueio sem sessão/token inválido verificados. Shell remoto agora serve Financeiro e Documentos com AuthGate e transporte bearer compartilhados; nenhuma chamada financeira roda antes da sessão. Restauração/renovação entre páginas locais corrigida. Prova nativa real concluída: sessão restaurada, lançamento sintético de R$ 1,23 criado/classificado no PostgreSQL via Oracle, navegação Documentos → Financeiro com persistência confirmada. Registro desconsiderado reversivelmente após ensaio. Pluggy oficial composto opcionalmente via bundle Vault vinculado ao proprietário; 74 testes de bootstrap/API/conector passam. Autenticação real das credenciais locais aceita pelo Pluggy, sem coletar contas/transações. Bundle Pluggy, Sheets, OAuth servidor e migração pessoal ainda pendentes; imagem com composição Pluggy implantada, sem ativar sincronização pessoal. |
| Infra/recuperação | Docker/Compose e CI ARM64/AMD64 com publicação privada comprovados. Deploy por digest/rollback testado isoladamente. Compartimento, rede com ingresso 80/443 e API 8080 em loopback, IAM restrito e buckets privados criados na OCI. VM AMD E2.1.Micro de 1 GB criada após falta de capacidade A1; substituta Running, Docker/Compose e administração pelo agente verificados. TLS público confiável verificado; API health 200 e sem sessão 401 após reboot da fi-runtime. CI 134025a passou em AMD64/ARM64 e publicou digest imutável. Diagnóstico corrigido: command-execution list confirmou inspeção e comando mínimo SUCCEEDED; a consulta anterior não era evidência válida de bloqueio. Console serial autorizado abriu no login Linux e foi encerrado/removido sem mudar senha. Dispatcher packaging/oci/deploy.py usa bucket privado, destino validado e wrapper Vault/rollback; monitor consulta command-execution get e omite logs, com 23 testes locais passando. Imagem 5c7bb92 promovida na OCI via artefato privado estruturado: execução SUCCEEDED/exit 0; HTTPS health 200 e sem sessão 401 após deploy. Digest bac1df82233eea23461b0cd05c1e269569eadc27db1ea46b2adff418d3722669. Configuração pública do host/recibo persistida no Cloud Shell. Conferência independente SUCCEEDED/exit 0: api/intake/drive com imagem correta, running, zero reinícios e sem OOM; API healthy e registro de rollback confere. Backup/restore ainda pendente. Somente recursos gratuitos autorizados. |

Projetos remotos registrados anteriormente: `fi-finance-synthetic` e
`fi-documents-synthetic`, Free/São Paulo; somente dados sintéticos. Vault tem registro
de um segredo de runtime documental. Não inferir que os demais recursos existem.
Conta/preço/quota precisam de nova consulta antes de novo provisionamento. Não tocar VM
de outra aplicação. A arquitetura reutiliza código em teste/produção por configuração.

## Próxima entrega e fila (substituir estado; não acrescentar diário)

1. **Provar um fluxo documental privado hospedado.** Bootstrap Supabase e conexão
   documental via Cloud Shell concluídos. Configurar identidade da instância e
   segredo financeiro, validar Auth sintético. Configurar runtime/bucket/IAM/TLS após
   conferir custo. Ligar OAuth Drive de servidor com state/PKCE e armazenamento Vault.
   Aceite: login → upload sintético → recibo/job → OCR worker → revisão → Drive →
   repetição idempotente, sem depender de Mac. Registrar limites de cada prova real.
2. **Fechar paridade financeira/API/UI desktop.** Sidebar e transporte autenticado comuns entregues. Completar configurações/integrações no servidor e reconciliação; manter modo local padrão até essa paridade. Preservar a janela instalada
   (entrypoints/desktop.py, pywebview), ligar a interface local à API HTTPS autenticada
   e manter SQLite local durante a transição. Sessão autenticada na UI financeira,
   configurações por usuário, Pluggy oficial/webhook/worker e OAuth Sheets próprios.
   Definir substituição/ponte explícita do Meu Pluggy. Sem exportar perfil ou cookies.
3. **Recuperação e corte.** Dump cifrado fora do banco/host, restore em destino isolado,
   reconciliação por domínio (contagens, IDs, valores, relações, estado exportado),
   pausa de escrita, janela de corte e retorno ensaiado. Só depois dados pessoais.
4. **Canal e histórico.** Escolher WhatsApp/Telegram por evidência de custo/elegibilidade;
   mesma entrada idempotente. Inventário histórico Drive e lotes aprovados; acabamento
   responsivo/PWA. Não confundir regra automática nova com aprovação retroativa.

Não executar uma prévia de migrations com papel runtime esperando DDL: o erro 42501
já foi identificado. A credencial de migração é distinta; privilégios exatos dependem
do SQL pendente, inclusive criação de papéis nas migrations iniciais. `--apply` é
explícito. Falta de credencial não justifica outro commit contendo só o mesmo bloqueio.

## Evidência desta revisão

O Sheets mantém uma única base de transações. Ao exportar um ano posterior ao
definido em `Períodos!B2`, o exportador cria `Listas de itens <ano>` a partir do
resumo existente com limites mensais próprios. A prévia informa as abas que serão
criadas. As fórmulas e os lançamentos do resumo original são preservados.

Junções e separações gravam a substituição dos originais e as derivadas na mesma
transação, com checagem de alterações concorrentes. A exportação marca originais
já presentes no Sheets como consolidados e inclui somente a derivada ativa.

Análise de investimentos mostra aportes, resgates, proventos e fluxo líquido
mensal em BRL pela mesma classificação usada na exportação. A planilha calcula
os valores das linhas 18–22 a partir da coluna de fluxo em `Transacoes`; a
reconciliação dos 12 meses confirmou 60 células e preservou as fórmulas de 23–25.
Aportes e resgates de cofrinho são classificados como renda fixa.
Na aba Investimentos, a conciliação mensal usa posições BRL observadas nas duas
datas de referência da mesma cobertura. Posições fora do fechamento ficam datadas;
aportes de renda fixa identificados em outro mês entram no ajuste de defasagem.
Sem posições comparáveis, a variação e a diferença ficam indisponíveis.

Decisões financeiras manuais de inclusão/exclusão prevalecem sobre atualizações
da fonte e detecção de faturas em SQLite e no merge PostgreSQL. Regressões cobrem
autotransferência reconsiderada, reabertura e prévia incremental do Sheets.
Transação FGTS indicada pela usuária reconsiderada no SQLite após backup íntegro;
elegibilidade de exportação conferida após executar as rotinas de abertura.
Exportação pontual do FGTS executada: uma linha atualizada; releitura pela API do
Sheets confirmou desconsiderada=não e categoria FGTS. Prévia posterior sem mudanças.
Executável macOS recompilado (o app aberto ainda era de 09/10); sondagem de abertura
agora usa HTTP direto em loopback, sem descoberta de proxy do sistema. Abertura real
e preservação da inclusão conferidas no app atualizado. Bundle inclui o arquivo de
política de certificados exigido pelo runtime Python; sem ele, SSLContext falhava
antes de conectar ao Sheets. Verificação TLS permanece ativa.

Sondagem inicial de capacidade (`packaging/containers/benchmark.py`): imagem Linux
ARM64 em VM local de 1 GB; grupo de processos limitado a 700 MiB, sem swap e a
0,125 CPU. API real, OCR português de três páginas sintéticas e processo Drive
ocioso: pico agregado de 275,3 MiB, OCR em 56,09 s, 102 sondagens HTTP sem erro
(máximo 103 ms), nenhum OOM. Não inclui SO/Docker no pico, integrações externas,
Drive ativo, arquivos no limite nem carga do menTi. Não prova capacidade de produção
ou segurança de compartilhar a VM existente; esses consumos ainda precisam ser medidos.

CI Linux ARM64/AMD64 no commit dd27845: **468 testes passaram; 35 foram ignorados** por arquitetura
(integrações opt-in e OCR exclusivo de macOS). TypeScript/Vite
compilou e as telas documental/financeira foram inspecionadas com dados sintéticos.
Wheel instalado fora do checkout abriu as duas UIs, API de categorias e incluiu os
11 SQLs PostgreSQL. Ruff passou nos módulos novos, CLI e adapters OCI alterados.

`tests/test_scoped_bootstrap.py` impede retorno a SQLite/Keychain no modo por
principal; `tests/test_hosted_bootstrap.py` exercita a composição via duas referências
Vault e APIs protegidas, com provedor sintético. Nenhuma integração externa foi
anunciada concluída com esses testes. Credenciais: consulta de presença confirmou
PAT Supabase presente em dotenv 0600, sem expiração e limitado aos dois projetos.
Conferência real: documentos v1–v8 e financeiro v1–v3, nomes/checksums compatíveis.
Corrigida compatibilidade do migrador com nomes históricos terminados em `.sql`.
OCI: sessão do console restabelecida; Cloud Shell leu a Vault e conectou ao banco
DOCUMENTAL com TLS verify-full e fi_app, sem consultar dados financeiros. O segredo
referia certificado inexistente no Linux; runtime agora aceita caminho de CA por
configuração, e o pacote pode incluir essa CA pública. Nenhuma senha foi alterada.
CI real [37852810658](https://github.com/SofiaRodFer/financial-interpreter/actions/runs/37852810658)
passou em ARM64 e AMD64 (459 testes por arquitetura antes dos quatro testes de quota).
Imagem publicada no GHCR como privada, vinculada ao commit 80af213. Actions/Packages
têm orçamento US$ 0 e Stop usage ativo; conta OCI continua Free Tier, sem upgrade.
Provisionador em `packaging/oci/provision.py` reaproveita recursos do projeto, valida
região de origem/armazenamento e não modifica recursos alheios. OCI retornou falta
de capacidade nas duas configurações A1. A alternativa AMD foi criada sem upgrade: nova
VM isolada de 1 GB/50 GB, dentro da cota de duas AMD/200 GB. menTi permanece intacto: métricas
OCI de sete dias (2.016 amostras de máximos de cinco minutos) indicam memória mediana
60,68%, pico 77,46%; compartilhar deixaria pouca margem. VM substituta confirmada:
cloud-init done, Docker 29.1.3/Compose 2.40.3 via Run Command, 530 MiB disponíveis e
45 GB livres. Disco anterior de 50 GB preservado na troca aprovada (total 147 GB).
Limites iniciais e deploy com token Vault temporário implementados; oito testes Linux
verificam login/limpeza e rollback (com e sem sudo). CI do commit 5ee7bff passou.
GHCR de leitura armazenado na Vault; banco financeiro tem segredo próprio, com IAM
aprovado e restrito a cada segredo. VM leu Vault e autenticou GHCR. Imagem AMD64
`sha256:1414b86aac854fd3be5686fc0f68047821710d5cd401225c01cd5191fb314a21`
instalada (246.905.997 bytes). Container `fi-api-smoke` em loopback: healthz 200,
API financeira sem login 401, running/OOMKilled=false, limite 192 MiB. Não é o deploy
completo dos três serviços nem prova de capacidade sob carga. O agente OCI demorou
a entregar comandos; um reinício da fi-runtime foi efetuado, sem tocar menTi.
`packaging/containers/smoke_hosted.py` comprovou API protegida, TLS verify-full nos dois
bancos (papel fi_app, somente SELECT 1) e OCR português de uma página sintética
na OCI: exit 0 em 8,334 s, container 256 MiB/0,5 CPU; não é teste de carga. O teste
não usa pg_stat_ssl para inferir TLS cliente/pooler, pois essa view pode descrever
o outro trecho da conexão. Cinco testes locais verificam isolamento do smoke e
redação de erros. Dotenv local alinhado aos DSNs runtime validados, sem alterar senhas.
Domínio sofiarodfer.com temporariamente indisponível (usuária resolve Homehost);
isso só adia DNS/HTTPS público, não desenvolvimento. Endpoint previsto: api-financeiro.
Conta Auth criada pela usuária; owner configurado. Deploy Compose real terminou com
exit 0 em 46,439 s: API healthy e workers intake/Drive em execução após 38 s.
Verificação posterior: 15 minutos, zero reinícios/OOM; API 92,98 MiB, intake
63,45 MiB e Drive 64,62 MiB em repouso. Não comprova jobs/OAuth/carga ativa.
Modo desktop remoto opt-in implementado: assets locais, API HTTPS, bearer existente,
sem montar backend/SQLite/Keychain local. CORS localhost é opt-in somente em hosted;
401 permanece obrigatório. Por enquanto cobre a UI documental, não a financeira legada.
Sessão desktop agora usa bridge nativa restrita à página local e Keychain por origem
da API; sem tokens em argumentos de processos, arquivos ou browser storage.
Security.framework passou criação/leitura/rotação/exclusão reais com sessão sintética.
Login/renovação real Supabase através do app empacotado ainda pendentes.
Regressão local: 497 testes passaram, 39 ignorados; quatro testes frontend e build
passaram. Inspeção visual confirmou mensagem/repetição quando a API está indisponível;
isso não comprova login remoto nem execução nativa empacotada.
Homehost: registro válido até 08/2027, nameservers dns-parking.com e plano de
hospedagem cancelado; painel de hospedagem indisponível, nenhum DNS alterado.
Restrição de conta pessoal implementada no verificador hosted, com fallback ao
owner dos workers. Testes aceitam a conta escolhida e recusam outra conta validada
pelo provedor. Ainda depende de implantar a nova imagem na OCI.
Proxy HTTPS preparado em Compose independente, imagem por digest e bind privado
por padrão. Teste real com certificado sintético validado: 401 sem token, bearer
preservado, raiz 404, upload excedente 413; HTTP/HTTPS adaptados para loopback.
Regressão local com Caddy: 499 testes passaram, 39 ignorados. O proxy ainda não foi
iniciado na OCI, e não houve emissão de certificado público nem abertura de portas.
Próximo passo: publicar API com TLS e
validar login/upload/worker; depois CD, OAuth Drive/Sheets e paridade financeira.
