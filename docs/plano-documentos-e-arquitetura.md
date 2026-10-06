# Evolução do Interpretador Financeiro: documentos, Drive e interface

> **Documento histórico.** O [pacote de implementação v2](plano-documental-v2/README.md) é a referência atual. Ele confirma organização por competência, acrescenta reorganização do acervo existente, regras por exemplo, recebimento com Mac desligado e a decisão condicionada WhatsApp/Telegram. Recomendações conflitantes e questões ainda abertas neste documento foram substituídas pela v2. O diagnóstico abaixo registra o estado observado na primeira revisão; não representa implementação concluída.

Data: 2026-10-06. Status: proposta para discussão; implementação não iniciada.

## 1. Direção e decisões

O app passa a reunir duas áreas conectadas: transações financeiras e documentos pessoais. O primeiro resultado útil será receber arquivos em lote, sugerir sua classificação, permitir correções e enviar os arquivos revisados para uma pasta escolhida no Google Drive.

Confirmado pela usuária nesta conversa:

- Uso pessoal, por enquanto.
- Organização por conta recorrente (Luz, Água, Internet etc.), depois ano/mês.
- Leitura local por padrão; IA externa opcional.
- Planejar antes de implementar, incluindo revisão do código e da UI.

Recomendação técnica: manter Python/FastAPI e SQLite, modularizar o backend e introduzir React + TypeScript + Vite gradualmente na interface. Um único aplicativo local com módulos bem delimitados é suficiente para esta etapa. Não há evidência de que trocar a linguagem do backend resolveria os problemas encontrados.

## 2. Diagnóstico do código e da interface

Inspeção realizada em 2026-10-06; contagens representam o estado observado.

| Evidência | Consequência para a evolução | Ação proposta |
| --- | --- | --- |
| `web.py`: 1.456 linhas, 46 decorators de rotas/middleware; modelos, regras, configuração e orquestração dentro de `create_app` | Novos fluxos aumentariam o acoplamento e dificultariam testes isolados | Extrair schemas, routers e serviços por módulo |
| `storage.py`: 1.701 linhas; `TransactionStore` também cuida de regras, contas, configurações, histórico e migrações | Documentos não devem virar mais uma responsabilidade dessa classe | Repositórios específicos e migrações numeradas |
| `static/app.js`: 2.087 linhas, estado global compartilhado e renderização por seletores/HTML | Fila, visualizador e progresso de documentos ampliariam interdependências | Componentes e estado por área; contratos tipados |
| `static/index.html`: 720 linhas; oito abas no mesmo nível | Navegação já extensa para acrescentar documentos e contas recorrentes | Navegação lateral com ações contextualizadas |
| Upload Bradesco em `web.py:1091` usa arquivo temporário e gera transações | Não existe acervo persistente de originais | Criar armazenamento de arquivos e entidade Document |
| `bradesco.py:62` extrai texto com pypdf e interpreta um layout específico | Não é um leitor genérico de comprovantes, fotos ou notas | Pipeline extensível de extração e classificação |
| `/api/transactions` carrega histórico e calcula sugestões por item; UI filtra/ordena em memória | Crescimento exige medir custo e limitar leitura/renderização | Paginação, filtros no servidor e sugestões sob demanda/cache quando necessário |
| `google_sheets.py:68` pede escopo de Sheets e guarda token próprio | Integração existente não autoriza Drive | Cliente Drive separado e autorização explícita para Drive |
| Inicialização do store contém alterações de schema e reparos; `web.py` cria o app ao importar | Importar módulos pode abrir/alterar banco | Separar composição, inicialização e migrações explícitas |

Pontos a preservar: domínio separado, `Decimal` para dinheiro, IDs estáveis, idempotência dos importadores e do Sheets, prioridade da classificação manual, conectores existentes, Keychain e testes de regressão.

Validação: os **117 testes existentes passaram** em execução com `.env` desativado e banco temporário. A UI atual foi inspecionada no navegador com banco vazio e integrações/Keychain substituídos por configuração isolada. Isso confirma a base atual, mas não valida desempenho com grandes acervos, qualidade de OCR, Google Drive nem a futura build macOS.

Observações visuais: título, ações, três cartões e abas ocupam aproximadamente metade da primeira janela de 1280×720; cartões de transações continuam visíveis em Importar arquivos. Há duas entradas para Importar dados e para Configurações. A linguagem é centrada em Sheets, e a importação informa que os arquivos não são armazenados. O novo acervo exige outra explicação e outro fluxo.

Uma alteração concorrente em `connectors/pluggy_api.py` apareceu durante a revisão. Não foi editada por este trabalho. A implementação futura deve partir do estado atualizado e preservar trabalho paralelo.

## 3. Experiência principal

1. **Adicionar documentos:** soltar PDFs, JPG/PNG e XML ou selecionar vários arquivos. CSV continua no importador de transações.
2. **Guardar o original:** registrar hash, tamanho e nome original antes de iniciar a leitura.
3. **Ler e sugerir:** identificar tipo, emitente/beneficiário, conta recorrente, datas, valor e categoria documental. Mostrar os motivos e os campos incertos.
4. **Revisar:** arquivo à esquerda e campos editáveis à direita; corrigir tipo, conta, categoria, competência e nome de saída. Oferecer “usar esta escolha como regra” separadamente.
5. **Aprovar:** guardar uma revisão local. A aprovação não envia automaticamente ao Drive no MVP.
6. **Enviar ao Drive:** mostrar pasta raiz, caminhos e nomes; enviar somente a seleção aprovada. Exibir progresso por arquivo, sucessos e falhas.
7. **Encontrar depois:** pesquisar por texto, fornecedor, conta, tipo e período; abrir original e acessar sua cópia no Drive.

Estados independentes:

- Leitura: na fila, lendo, aguardando senha, concluída, falhou.
- Revisão: pendente ou aprovada, com versão da decisão.
- Drive: não enviado, na fila, enviando, enviado, alteração pendente, falhou.

Corrigir metadados após envio preserva o arquivo remoto atual e marca alteração pendente. A próxima operação de envio mostra o movimento/renomeação proposto. Reprocessar uma leitura nunca apaga campos confirmados pela usuária.

## 4. Organização e nomenclatura

Estrutura recomendada, respeitando a preferência por conta recorrente:

```text
Documentos/
  Contas/
    Luz/
      2026/
        10/
          2026-10_Luz_Fatura_a1b2c3d4.pdf
          2026-10_Luz_Comprovante_e5f6a7b8.pdf
    Água/2026/10/...
    Internet/2026/10/...
    Condomínio/2026/10/...
  Notas fiscais/
    Casa/2026/10/...
    Saúde/2026/10/...
  Outros/
    2026/10/...
```

Os nomes e valores dos exemplos são ilustrativos. O sufixo representa um ID curto estável; não se deve deduplicar pelo nome. Preservar nome original como metadado. Limitar tamanho, sanear separadores/caracteres de controle e resolver colisões; valor e CPF/CNPJ não precisam aparecer no nome.

**O mês da pasta é uma decisão importante:** para contas recorrentes, recomendar competência da cobrança, independentemente do dia em que foi paga. Para notas, usar data de emissão. Um comprovante vinculado a uma cobrança herda a competência confirmada dessa cobrança. Sem vínculo ou competência identificável, sugerir o mês do pagamento com indicação de origem e exigir revisão. Não usar silenciosamente o mês do upload.

Fatura e comprovante permanecem na mesma pasta mensal. Uma segunda via diferente é preservada como outro arquivo/versão relacionada, sem substituir o original. Duas cobranças da mesma conta no mesmo mês são permitidas. Se houver duas contas de luz, usar nomes como “Luz — Casa” e “Luz — Apartamento”; trocar de fornecedor não precisa criar outra conta recorrente.

Separar três conceitos:

- **Tipo documental:** fatura, boleto, comprovante, NF-e, NFC-e, NFS-e, recibo ou outro.
- **Categoria documental / conta recorrente:** determina a organização e a pasta.
- **Classificação financeira:** continua vinculada às transações; pode ser sugerida a partir do documento, mas não é automaticamente substituída.

Uma nota ligada a uma conta recorrente pode ficar no dossiê mensal dessa conta e aparecer no filtro “Notas fiscais” sem outra cópia física. A pasta é uma forma de apresentação; o catálogo local mantém relações e busca.

## 5. Leitura, classificação e notas fiscais

Pipeline proposto:

```text
original → identificação do formato → extração → normalização de campos
         → regras/histórico → sugestões com evidência → revisão → envio opcional
```

- PDF com texto: extrair texto antes de considerar OCR.
- Imagem/PDF escaneado ou página sem texto útil: OCR local em português. PDFs mistos devem ser tratados por página. pypdf não realiza OCR; será necessário um adaptador próprio ([documentação pypdf](https://pypdf.readthedocs.io/en/stable/user/extract-text.html)).
- XML: parser estruturado, com namespaces e versão do leiaute; não usar OCR.
- Motor OCR: escolher após uma prova curta com amostras e teste de empacotamento macOS. Comparar qualidade, tempo, memória, licença e dependências antes de fixar o motor.
- IA externa: adaptador opcional, desativado inicialmente. A usuária escolhe os arquivos/conteúdo enviados e vê o provedor e a estimativa de custo antes do uso. Não acionar automaticamente como consequência de falha local.
- Registrar evidência por campo: texto/trecho ou caminho XML, página quando disponível, extrator e versão. Confiança “alta/média/baixa” é uma heurística a calibrar, não uma probabilidade garantida.
- Precedência: correção manual > regra pessoal explícita > sugestão por histórico > heurística/IA. Regras novas não devem reescrever documentos aprovados em massa sem prévia.
- Texto dos documentos é dado não confiável: não pode comandar ferramentas, abrir links, modificar regras ou autorizar envio à nuvem.

Para notas fiscais, distinguir o documento eletrônico e suas representações. DANFE é documento auxiliar da NF-e ([SEFAZ-SP](https://www.fazenda.sp.gov.br/nfe/modelo.asp)); guardar XML e PDF quando disponíveis, relacionados à mesma nota, sem tratar um como duplicata descartável do outro.

No primeiro suporte estruturado a NF-e: modelo, chave de acesso, número, série, emissão, emitente, destinatário e total; protocolo quando presente, com proveniência. Validar forma/chave e consistência não equivale a consultar situação atual na SEFAZ ou validar integralmente assinatura/autorização. A UI deve dizer “dados lidos”, e situação fiscal “não consultada” quando aplicável.

NF-e, NFC-e e NFS-e precisam de leitores distintos. Para leiautes ainda não suportados, preservar original, permitir classificação manual e informar a limitação. Captura automática na SEFAZ, certificados, manifestação, eventos/cancelamento e diversidade de NFS-e ficam em evolução separada. Receber PDF não significa conseguir obter XML automaticamente.

## 6. Modelo de dados e relações

| Entidade proposta | Responsabilidade |
| --- | --- |
| `document_blobs` | Conteúdo imutável no disco, SHA-256, MIME verificado, tamanho, referência de armazenamento |
| `documents` | Registro do arquivo, nome original, tipo, metadados confirmados, período, origem e estados |
| `document_extractions` | Resultado versionado, texto/JSON, extrator, evidências, sugestões e erros |
| `recurring_accounts` | Contas recorrentes com ID estável, nome e identificadores opcionais de contrato/instalação |
| `document_groups` e membros | Dossiê de uma cobrança/nota: reúne fatura, comprovante, PDF/XML e outras representações |
| `document_transaction_links` | Relação muitos-para-muitos com transações e indicação de vínculo sugerido/confirmado |
| `document_rules` e `document_categories` | Regras e catálogo próprios, com IDs independentes de nomes/pastas |
| `drive_bindings` / `drive_folders` | Conta Google, raiz, IDs remotos, revisão enviada, hash e mapeamento de pastas |
| `jobs` e histórico de decisões | Trabalho pendente, tentativas, progresso, alterações e recuperação |

Valores monetários: `Decimal` e moeda; persistência exata. Separar emissão, vencimento, pagamento, competência e data de importação; campos ausentes permanecem ausentes.

Hash idêntico detecta o mesmo arquivo e evita guardar outra cópia. Mesmo fornecedor/valor/data indica apenas possível duplicidade. PDF e XML com a mesma chave fiscal se relacionam; uma digitalização e um PDF de mesma aparência não devem ser fundidos automaticamente.

Documento não cria movimentação financeira automaticamente. Uma fatura pode ter vários pagamentos e um pagamento pode cobrir várias cobranças. O primeiro vínculo será manual/assistido. Eventual criação de lançamento a partir do documento exige fluxo próprio com prévia e deduplicação contra Pluggy/CSV/manual. A transação mantém sua data de caixa; a pasta pode usar competência.

Junções/separações existentes precisam continuar rastreáveis: preservar vínculo ao registro original e exibir suas relações. Não transferir valores/vínculos para transações derivadas silenciosamente.

## 7. Integração com Google Drive

O Drive será destino opcional dos originais aprovados. O SQLite local continua sendo o catálogo e a fonte das decisões. Funcionar offline para receber/revisar; retomar envios quando o app estiver aberto e houver conexão. “Enviado ao Drive” não significa backup completo do aplicativo.

Autorização proposta: cliente específico de Drive, credenciais/escopos separados logicamente dos de Sheets, tokens no Keychain. Preferir `drive.file`, que permite acesso aos arquivos criados ou compartilhados com o app ([escopos oficiais](https://developers.google.com/workspace/drive/api/guides/api-specific-auth)). O token atual de Sheets não deve ser presumido suficiente.

Configuração: oferecer criar “Documentos” pelo app ou selecionar pasta existente com Google Picker. Guardar ID da raiz, conta Google e capacidade de escrita, sem procurar apenas pelo nome. Um link/ID colado não concede permissão por si só. A seleção da pasta não deve ser tratada como autorização garantida para ler todo acervo preexistente. Validar esse fluxo num experimento antes do conector completo.

No app desktop, autenticação pelo navegador do sistema; testar seleção de pasta e retorno ao servidor local com portas variáveis. A documentação trata o fluxo OAuth próprio de apps instalados ([Google OAuth desktop](https://developers.google.com/identity/protocols/oauth2/native-app)). O funcionamento do Picker no fluxo escolhido e o consentimento são pontos de validação, não capacidades já testadas.

Operação:

1. Preparar prévia vinculada à revisão aprovada e à raiz escolhida. Mudança nesses dados invalida a prévia.
2. Resolver/criar a árvore por IDs e hierarquia; persistir cada vínculo de pasta. Nomes iguais não são prova de identidade.
3. Registrar operação local antes da chamada remota; usar chave única por documento/destino/revisão e impedir tarefas concorrentes equivalentes.
4. Usar upload retomável e ID remoto pré-gerado quando aplicável a arquivos/pastas. Persistir IDs antes da criação; em timeout, consultar o ID/estado da sessão antes de repetir. Metadados privados `appProperties` auxiliam recuperação, mas não garantem unicidade por si sós ([uploads](https://developers.google.com/workspace/drive/api/guides/manage-uploads), [IDs](https://developers.google.com/workspace/drive/api/reference/rest/v3/files/generateIds), [propriedades](https://developers.google.com/workspace/drive/api/guides/properties)).
5. Confirmar resultado remoto e só então marcar revisão enviada. Falha parcial mantém sucesso dos demais arquivos.
6. Atualizar nome/pasta do mesmo ID quando a usuária reenviar uma classificação alterada. O Drive usa IDs de pasta em `parents` ([pastas](https://developers.google.com/workspace/drive/api/guides/folder)).

Erros visíveis e recuperáveis: conexão, cota, token revogado, permissão perdida, raiz excluída e conflito com edição remota. Repetir falhas transitórias com atraso; reconectar quando necessário. Não recriar arquivo/pasta apagado ou sobrescrever modificação remota silenciosamente.

MVP: envio app → Drive. Importação automática do Drive, sincronização bidirecional, exclusão espelhada, pastas compartilhadas por equipes e envio autônomo ficam fora. Reclassificar localmente não autoriza exclusão remota. Arquivos continuam privados conforme as permissões já existentes da pasta escolhida; o app não altera compartilhamento.

## 8. Arquitetura recomendada

```text
src/financial_interpreter/
  app.py                     # composição e inicialização explícita
  modules/
    transactions/            # transações, classificação e vínculos financeiros
    documents/               # ingestão, revisão e acervo
    recurring_accounts/      # cadastro e dossiês mensais
    analysis/
    reconciliation/
    settings/
  integrations/
    pluggy/
    google_sheets/
    google_drive/
    extraction/              # PDF, imagens/OCR, XML; IA opcional
  infrastructure/
    database/                # conexão, transações, migrações numeradas
    files/                   # armazenamento de originais e derivados
    jobs/                    # fila persistida e execução limitada
    secrets/                 # Keychain
  static/                    # bundle distribuído
frontend/
  src/app/                   # navegação e rotas
  src/features/              # documentos, transações, análise, integrações
  src/shared/                # componentes, formatos, cliente da API
```

Dentro de cada módulo, separar rotas/schemas, casos de uso e persistência conforme necessário, sem criar camadas vazias. A extração de routers é suportada diretamente pelo FastAPI ([APIRouter](https://fastapi.tiangolo.com/tutorial/bigger-applications/)).

Backend: Python tipado, validação de entrada/saída e regras fora das rotas. SQL parametrizado e repositórios específicos; não é necessário introduzir um ORM para começar. Migrações numeradas e registradas, com cópia SQLite consistente antes de mudanças e teste de restauração.

Frontend: React + TypeScript é a proposta para componentes com estado (fila, preview, editor, progresso). Vite gera assets estáticos; Node é ferramenta de desenvolvimento/build, não um servidor adicional a distribuir. Adoção gradual é viável ([React em projeto existente](https://react.dev/learn/add-react-to-an-existing-project)). Começar por Documentos e navegação; manter telas antigas durante a transição. Uma área não deve ter seu DOM controlado simultaneamente pelo JavaScript antigo e pelo React.

API: modelos de resposta explícitos e tipos do cliente derivados do contrato OpenAPI; contratos antigos preservados durante a extração. Paginar documentos desde o início, com filtros e busca no backend. IDs e valores monetários não devem perder precisão ao cruzar a API.

Tarefas: registrar fila no SQLite e executar leitura/OCR fora da requisição, com concorrência limitada. Trabalho em processo separado permite encerrar OCR travado. Recuperar tarefas interrompidas ao abrir o app; não depender de fila só em memória. Um worker local basta inicialmente; não introduzir Redis/Celery ou serviços distribuídos sem necessidade demonstrada.

SQLite: manter para uso pessoal, com transações curtas, controle de concorrência e índices medidos. Considerar outro banco quando houver acesso simultâneo remoto/multiusuário ou gargalo de escrita demonstrado. Guardar arquivos fora do banco, sob IDs internos, sem expor caminhos arbitrários pela API.

## 9. Interface proposta

Navegação principal:

- **Documentos:** Caixa de entrada, Biblioteca e Contas recorrentes.
- **Transações:** Revisar e Classificar; Lançamento manual vira ação dessa área.
- **Análise:** mantém indicadores, comparação e planejamento.
- **Integrações:** Google Drive, Google Sheets/Conferir planilha e Pluggy.
- **Configurações:** preferências, categorias/regras, armazenamento e backup.

“Adicionar documentos” é a ação principal da área de documentos. “Importar transações” identifica claramente o fluxo de PDF Bradesco/CSV. Remover contadores financeiros globais; mostrar informações do contexto aberto. Manter identidade visual sóbria, tons verdes e componentes familiares.

Caixa de entrada: fila com pendências e leitura em andamento. Revisão com visualizador e campos lado a lado; permitir avançar para o próximo arquivo sem perder alterações. Evidências e campos incertos perto de cada decisão. Prévia do caminho no Drive atualiza ao editar, antes de aprovar.

Biblioteca: lista pesquisável, filtros por tipo/conta/período/status do Drive, acesso ao original e documentos relacionados. Contas recorrentes: dossiês por mês, mostrando presença de fatura/comprovante. Falta de comprovante não prova que uma conta está em atraso ou não foi paga.

Em telas menores, lista → detalhe, com botão Voltar; visualizador e formulário empilhados. Usar rotas navegáveis, foco previsível, rótulos acessíveis, teclado, erros persistentes e status com texto além da cor. Notificações breves não substituem histórico de processamento.

Duas alternativas para discutir: “Revisão lado a lado”, para conferência cuidadosa, e “Fila compacta”, para classificar muitos arquivos. A proposta principal é combinar revisão detalhada na Caixa de entrada com lista compacta na Biblioteca. O estudo visual usa somente exemplos fictícios e ações simuladas.

O estudo foi inspecionado em larguras de 1.024 e 360 pixels. Foram exercitadas seleção de documento, alteração de conta com atualização do caminho, aprovação sem envio automático, prévia simulada de envio e troca entre as duas alternativas. A navegação das outras áreas e a recepção de arquivos são apenas representadas neste estudo; não integram uma implementação funcional.

## 10. Integridade e recuperação

- Gravar arquivo de forma atômica antes de marcar ingestão concluída; lidar com disco cheio e recuperar temporários órfãos.
- Original imutável; texto extraído, imagens de preview e OCR são derivados removíveis/regeneráveis. Não regravar XML assinado para “normalizar”.
- Validar conteúdo/MIME e impor limites de tamanho, páginas, pixels, tempo e memória; arquivo problemático não impede os demais do lote. XML sem entidades externas/DTD e sem resolver recursos remotos.
- PDF com senha: solicitá-la por arquivo/grupo compatível e usá-la só na memória. O original enviado permanece protegido, salvo opção explícita futura de cópia derivada.
- Arquivos locais com permissões restritas; omitir conteúdo financeiro e tokens de logs. API local vinculada a loopback; rever validação de origem/sessão ao introduzir acesso a documentos e operações remotas.
- Backup completo deve incluir banco, originais e manifesto de hashes. O backup atual cobre SQLite, não o futuro acervo. Testar restauração numa pasta/base separada. Não salvar refresh tokens no manifesto nem no Drive.
- Não deduzir que o Drive reconstrói regras, relações, decisões ou histórico. Recuperação a partir do Drive é um recurso próprio posterior.

## 11. Sequência de entrega e critérios de saída

| Etapa | Entrega | Critério de saída |
| --- | --- | --- |
| 0 — Validar o desenho | Taxonomia, datas/pastas, amostras e estudo visual | Confirmar fluxo com contas reais de exemplo e definir formatos prioritários |
| 1 — Preparar a base | Extrair composição/rotas/serviços; migrações versionadas; introduzir build de frontend | Regressão existente passa; IDs/classificações preservados; app macOS abre assets empacotados |
| 2 — Documentos locais | Originais, lote, hash, fila persistida, revisão manual e busca | Reimportação idêntica não duplica; falha de arquivo é isolada; fechar/abrir recupera trabalho; backup/restauração inclui arquivos |
| 3 — Leitura assistida | PDF textual, JPG/PNG e OCR local; regras e evidência | Campos comparados com amostras rotuladas; ambiguidade vira revisão; correção manual sobrevive ao reprocessamento |
| 4 — Google Drive | Prova OAuth/pasta, prévia, pastas e envio idempotente | Duplo clique, timeout após criação, reinício, falha parcial e reclassificação não duplicam; permissão revogada é recuperável |
| 5 — Notas e vínculos | NF-e XML/PDF, grupos documentais, vínculo a transações e visão mensal | PDF/XML agrupados sem perda; chave/valores conferidos; nenhuma despesa duplicada; leiaute não suportado é explícito |
| 6 — Expansões | IA opcional, mais leiautes fiscais e captura de outras fontes | Priorizar conforme problemas reais do uso inicial |

O primeiro ciclo completo termina na etapa 4: receber → sugerir → corrigir → aprovar → enviar → localizar. PDFs de notas já podem ser guardados e classificados nesse ciclo; interpretação estruturada fiscal mais ampla entra na etapa 5. Prova de empacotamento de OCR e prova de OAuth/pasta devem ocorrer cedo para descobrir impedimentos antes de construir os fluxos completos.

Não bloquear valor por uma reescrita total: modularizar primeiro o necessário para Documentos; migrar as demais telas em lotes independentes. Evitar atualizar todas as dependências junto com a reorganização. Cada lote tem escopo, regressão e retorno à versão anterior definidos.

Conjunto inicial de avaliação sugerido: 30–50 arquivos representativos, incluindo PDF com texto, escaneado, foto, protegido por senha, duplicata, segunda via, competência diferente do pagamento e nota com XML/PDF. Rotular os campos esperados; medir acerto por campo, taxa de revisão e duração por arquivo. Não prometer taxa de acerto antes disso.

## 12. Pontos para a próxima rodada

Recomendações ainda abertas a ajuste: competência como mês das contas, emissão como mês de notas, categorias iniciais e convenção de nomes. Selecionar quais contas/fornecedores aparecem com mais frequência e qual família de notas tem prioridade (NF-e de compras, NFC-e de mercado ou NFS-e de serviços).

Não são necessários agora: dados de acesso ao Drive, credenciais de IA, migração de linguagem do backend ou mudanças na base real. Quando começar a implementação, o primeiro lote deve preparar a estrutura e o módulo de documentos locais, mantendo o app atual funcionando.
