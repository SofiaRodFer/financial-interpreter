# Projeto: requisitos, arquitetura e fila atual

Atualizado em 2026-10-08. Fonte normativa curta após revisão da implementação.
Histórico detalhado: `archive/2026-10-08/`; seus estados antigos não prevalecem aqui.

## Resultado esperado

Migrar o Interpretador Financeiro completo para API autenticada compartilhada por
web/futuro mobile, incorporando organização documental. Uso pessoal inicialmente.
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
| API hospedada | Composição implementada com dois bancos, Auth, intake, consulta/revisão, destinos, grupos e planos Drive. Testada com dependências sintéticas; ainda sem deploy real OCI. |
| PostgreSQL | Adaptadores e migrations documentos v1–v8 / financeiro v1–v3. Históricos dos dois projetos conferidos via API oficial com PAT restrito; versões e checksums atuais, sem DDL. |
| OCR/worker | Tesseract português + Poppler e worker implementados; falta execução Linux OCI real com amostras sintéticas e reinício/retry. |
| Credenciais | Leitor/escritor Vault, suporte SDK a identidade de instância e perfil local explícito, transferência segura para dotenv. PAT de banco restrito criado sem expiração por pedido da usuária e verificado; acesso à Vault provado pelo Cloud Shell. Instância criada; Run Command e administração Docker autorizada provados na VM substituta. Acesso à Vault pela identidade ainda precisa de prova real. |
| UI/Auth/Google | UI documental com AuthGate/fila. Login real e OAuth servidor Drive/Sheets pendentes; a interface financeira legada ainda precisa consumir a sessão autenticada. |
| Infra/recuperação | Docker/Compose e CI ARM64/AMD64 com publicação privada comprovados. Deploy por digest/rollback testado isoladamente. Compartimento, rede sem ingresso, IAM restrito e buckets criados na OCI. VM AMD E2.1.Micro de 1 GB criada após falta de capacidade A1; substituta Running, Docker/Compose e administração pelo agente verificados. CD real, TLS e backup/restore pendentes. Somente recursos gratuitos autorizados. |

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
2. **Fechar paridade financeira/API/UI.** Sessão autenticada na UI financeira,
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
verificam login/limpeza e rollback (com e sem sudo). Fluxo remoto ainda não executado.
Próximo passo: concluir MFA GitHub e credencial GHCR de leitura, configurar os segredos
e owner de runtime, instalar imagem e validar consumo real; depois ligar CD
com credencial restrita, completar Auth/OAuth e executar o fluxo documental real.
