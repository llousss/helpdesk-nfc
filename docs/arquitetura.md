# Arquitetura do HelpDesk

Estado ao fim da **V2 (fases 01 a 08)**. Decisões em [`decisoes/`](decisoes/README.md); segurança em
[`seguranca.md`](seguranca.md). Diagramas em Mermaid (C4: contexto,
contêineres e componentes), renderizados pelo GitHub.

## 1. Contexto

```mermaid
C4Context
  title HelpDesk do TI de uma transportadora — contexto
  Person(colab, "Colaborador", "Abre chamado (portal, etiqueta QR/NFC, e-mail), acompanha, conversa, avalia")
  Person(tec, "Técnico do TI", "Fila, inventário, dispositivos, ações remotas de baixo/médio risco, relatórios operacionais")
  Person(adm, "Administrador do TI", "Tudo do técnico + equipe, configurações, auditoria, LGPD, ações de alto risco, todos os relatórios")
  System(hd, "HelpDesk", "Flask + Waitress + SQLite no servidor 198.51.100.10 (porta PORTA; homologação em outra porta)")
  System_Ext(caddy, "Caddy (proxy-caddy)", "HTTPS interno em suporte.empresa.exemplo:443, CA própria")
  System_Ext(gmail, "Gmail / Workspace", "SMTP (saída) e IMAP (caixa dedicada, desligada)")
  System_Ext(wpp, "wpp-gateway", "WhatsApp oficial; só 127.0.0.1, token próprio (rota do HelpDesk pendente)")
  System_Ext(painel, "Painel do servidor", "painel de serviços: publica, testa na instância 18000, reinicia, backup zip, health /saude, botão Usuários")
  System_Ext(agente, "Agente TI", "Serviço nas máquinas Windows: vida, inventário, ações do catálogo; só conexões de saída")
  Rel(colab, caddy, "Portal e login", "HTTPS")
  Rel(colab, hd, "Etiqueta /e/<código>", "HTTP na LAN/Wi-Fi")
  Rel(tec, caddy, "Usa", "HTTPS")
  Rel(adm, caddy, "Usa", "HTTPS")
  Rel(caddy, hd, "reverse_proxy 127.0.0.1:8000", "HTTP local")
  Rel(hd, gmail, "Avisos e códigos (SMTP); respostas por e-mail (IMAP, desligado)")
  Rel(hd, wpp, "POST /interno/helpdesk/mensagens (WPP_MODO)")
  Rel(painel, hd, "Atualiza, testa, GET /saude, usuarios.py json")
  Rel(agente, hd, "/api/agente/v1 (Ed25519 nos dois sentidos)", "HTTP na LAN, nunca redirecionado")
```

Fora do HelpDesk: o banco do ERP **não** é usado. Não há variante ERP web. Nada fica exposto na
internet.

## 2. Contêineres

```mermaid
C4Container
  title HelpDesk — contêineres (servidor 198.51.100.10)
  Person(pessoas, "Colaboradores e TI")
  System_Ext(maquinas, "Máquinas com o agente")
  System_Boundary(srv, "Servidor 198.51.100.10 (Windows, serviços WinSW do painel)") {
    Container(caddy, "proxy-caddy", "Caddy 2", "TLS 443 → 127.0.0.1:8000")
    Container(app, "helpdesk: app.py + pacote helpdesk", "Python 3.13, Flask, Waitress (32 threads)", "Telas, API do agente, regras, auditoria")
    Container(thr, "Threads em segundo plano", "dentro do mesmo processo", "tarefas (1/min) e envio de notificações (5 s)")
    ContainerDb(db, "helpdesk.db", "SQLite", "chamados, conversa, inventário, agente, ações, notificações, auditoria, configurações")
    Container(up, "uploads/", "Pasta", "Anexos, NF do equipamento, imagens da Ajuda, pacotes do agente")
    Container(bk, "backups/ e HELPDESK_BACKUPS", "Pastas", "antes de cada migração; cópia diária + espelho de uploads + âncoras")
    Container(cli, "usuarios.py / python -m helpdesk", "CLI", "contas do TI, migrar, verificar, backup, rotas")
    Container(teste, "helpdesk-teste", "mesmo código, porta 18000", "homologação: cópia dos dados de produção, env_teste")
  }
  System_Ext(gmail, "Gmail SMTP/IMAP")
  System_Ext(wpp, "wpp-gateway 127.0.0.1:8091")
  Rel(pessoas, caddy, "HTTPS")
  Rel(pessoas, app, "HTTP (etiquetas)")
  Rel(maquinas, app, "HTTP /api/agente/v1")
  Rel(caddy, app, "HTTP local")
  Rel(app, db, "sqlite3")
  Rel(thr, db, "sqlite3 (trava por tarefa)")
  Rel(app, up, "grava/serve")
  Rel(thr, bk, "backup diário 01:30")
  Rel(cli, db, "sqlite3")
  Rel(thr, gmail, "SMTP / IMAP")
  Rel(thr, wpp, "HTTP local")
```

## 3. Componentes (pacote `helpdesk/`)

Regra de dependência: `web → servicos → db`. Serviços não importam Flask, recebem a conexão (a transação é de quem
chama) e o `Ator`; toda escrita passa por um serviço, que audita na mesma transação. Mensagens (e-mail, WhatsApp,
sino) são montadas no serviço e entregues à central **depois do commit**.

### 3.1 Camada web (blueprints finos)

```mermaid
C4Component
  title helpdesk/web — blueprints
  Container_Boundary(web, "web/") {
    Component(pub, "publico", "Blueprint", "/, /abrir-chamado, /e/<código> (+1), /login, /login/codigo, /convite/<token>")
    Component(col, "colaborador", "Blueprint", "/entrar, /meus-chamados, /chamado/<id>, /ajuda, /avisos, /preferencias")
    Component(ti, "ti", "Blueprint", "/admin (fila, SSE), /admin/chamado/<id>, equipamentos, suprimentos, dispositivos, ações remotas, avisos, Ajuda, respostas, sino, conta, ranking/relatórios, etiquetas, cartaz")
    Component(adm, "admin", "Blueprint", "equipe, grupos, configurações, regras, auditoria, sistema (saúde), privacidade, agente, política das ações, excluir")
    Component(api, "api + saude", "Blueprints", "/api/saude, /saude (health do painel)")
    Component(apiag, "agente_api", "Blueprint", "/api/agente/v1: registrar, vida, inventario, comandos, comandos/<id>/estado, atualizacao/<versão>")
  }
  Container_Boundary(seg, "seguranca/") {
    Component(perm, "permissoes", "MATRIZ + pode() + @exige/@publica", "única fonte de quem pode o quê")
    Component(sess, "sessao, csrf, cabecalhos, proxy, reautenticacao", "", "login, Ator, token CSRF, CSP/HSTS/https, X-Forwarded só do proxy, senha+código há < 5 min")
    Component(cripto, "senhas, totp, assinatura, limitador", "", "política de senha, TOTP, Ed25519, limite por IP/chave")
  }
  Rel(pub, perm, "@exige / @publica")
  Rel(col, perm, "@exige (regra de dono)")
  Rel(ti, perm, "@exige")
  Rel(adm, perm, "@exige + @exige_reautenticacao")
  Rel(apiag, cripto, "assinatura do pedido e da resposta")
```

Toda rota declara a permissão; `python -m helpdesk rotas` lista cada rota com a sua, e o app **não sobe** com rota
sem `@exige`/`@publica` (teste da matriz percorre rota × papel).

### 3.2 Camada de serviços e dados

| Área | Serviços (`servicos/`) | Repositórios (`db/repositorios/`) |
|---|---|---|
| Chamados e portal | `chamados`, `portal`, `acesso` (código por e-mail), `atendimento`, `fila`, `sla`, `automacao`, `categorias`, `anexos`, `conhecimento` | `chamados`, `portal`, `colaboradores`, `mensagens`, `fila`, `console`, `conhecimento`, `anexos` |
| Inventário | `equipamentos`, `inventario` (NF, movimentação, preventiva, suprimentos), `etiquetas` (QR) | `equipamentos`, `inventario` |
| Equipe e segurança | `contas`, `dois_fatores`, `sessoes`, `bloqueio`, `grupos`, `auditoria`, `privacidade` | `usuarios`, `sessoes`, `grupos`, `auditoria`, `privacidade` |
| Configuração e sistema | `configuracoes` (seções versionadas), `saude`, `backup`, `alertas` | `config_versoes`, `sistema` |
| Agente e ações | `agente`, `agente_versoes`, `acoes` | `agente`, `acoes` |
| Notificações | `central` (fila, preferências, dedup, agrupamento), `canais` (SMTP/log, wpp-gateway/log), `preferencias`, `entrada_email`, `notificacoes` (textos), `exportar` (CSV/XLSX) | `notificacoes` |
| Relatórios (fase 08) | `relatorios` (indicadores das abas, filtros, mediana/p90, `TABELAS` exportáveis; sem tabela própria) e `exportar` | `relatorios` (só leitura das tabelas acima) |

Outros módulos: `config.py` (lê e valida o ambiente), `datas.py` (UTC no banco, horário local na tela),
`observabilidade.py` (anel com os últimos 50 avisos/erros do log, mostrados em Sistema, com segredo mascarado),
`tarefas.py` (threads em segundo plano), `db/migrador.py` (migrações com backup).

## 4. Fluxos de dados principais

### 4.1 Abrir chamado (portal ou etiqueta)

```mermaid
sequenceDiagram
  autonumber
  actor C as Colaborador
  participant W as web (publico/colaborador)
  participant S as servicos (chamados/portal/automacao/sla)
  participant R as db/repositorios
  participant N as central de notificações
  C->>W: GET /e/TI-0042 (QR/NFC) ou /abrir-chamado
  W->>R: equipamento, chamados abertos, incidente ligado, artigos sugeridos
  W-->>C: página (botão +1 se já existe chamado parecido)
  C->>W: POST (problema, descrição, anexos)
  W->>W: CSRF (logado), limite por IP/conta, anexo conferido pelo conteúdo
  W->>S: abrir()
  S->>R: INSERT chamado + anexos; regras de automação; prazos de SLA; auditoria
  S-->>W: id + mensagens
  W->>N: correio.enviar(msgs) depois do commit
  N->>R: fila (notificacoes) + sino (notificacoes_internas)
  Note over W,R: a fila do TI recebe o evento ao vivo (/admin/eventos, SSE)
```

### 4.2 Notificação

```mermaid
flowchart LR
  A[regra de negócio] -->|Mensagem: evento + chamado| B[correio.enviar<br>depois do commit]
  B --> C[central.enfileirar<br>preferências, silêncio, dedup 10 min, agrupa 3-10 min]
  C --> Q[(notificacoes)]
  C --> S[(notificacoes_internas: sino)]
  Q --> T[thread de envio a cada 5 s<br>reserva atômica]
  T -->|EMAIL_MODO| E[SMTP ou log]
  T -->|WPP_MODO| G[wpp-gateway ou log]
  T -->|falha| Q
  Q -->|desistida após 1/5/15/60/180 min| P[Admin › Sistema › Notificações]
```

Detalhes em [`notificacoes.md`](notificacoes.md).

### 4.3 Agente e ação remota

```mermaid
sequenceDiagram
  autonumber
  actor T as Técnico/Admin (https)
  participant W as web/ti (acoes)
  participant S as servicos/acoes
  participant DB as acoes_remotas
  participant A as Agente na máquina
  participant API as /api/agente/v1
  T->>W: pedir ação (motivo, chamado; alto risco: senha + código)
  W->>S: permissão do risco, https, chave geral, política, parâmetros
  S->>DB: INSERT (aguardando) + auditoria
  A->>API: POST /vida (assinado) a cada ~1 min
  API-->>A: resposta assinada {acoes: {ligadas, pendentes}}
  A->>API: GET /comandos
  API->>S: entregar(): monta e assina cada comando (10 min, id único)
  API-->>A: comandos assinados
  A->>A: confere assinatura, destino, validade, id, catálogo, parâmetros; executa (ou simula)
  A->>API: POST /comandos/<id>/estado (executando, concluída, falhou, revertida...)
  API->>S: receber_estado(): atualiza, nota interna no chamado, auditoria
  S-->>T: página da ação ao vivo (SSE)
```

Troca de IP: o agente só marca "aplicado" falando **pelo IP novo**; sem isso no prazo, volta sozinho
([`agente.md`](agente.md), ADR 0013).

### 4.4 Relatório e exportação (fase 08)

```mermaid
sequenceDiagram
  autonumber
  actor U as Técnico/Admin
  participant W as web/ti (relatorios)
  participant S as cálculo dos relatórios
  participant R as repositórios (só leitura)
  participant X as servicos/exportar
  participant AU as auditoria
  U->>W: GET /admin/relatorios[/onde-doi|/desempenho|/custo]?período, setor, categoria
  W->>W: @exige(relatorio.operacional); /custo e os blocos de pessoas: relatorio.todos
  W->>S: indicadores do período e do período anterior
  S->>R: SELECT parametrizados
  S-->>W: números + séries (minutos úteis, mediana, p90)
  W-->>U: tabela + gráfico SVG/CSS com a tabela equivalente
  U->>W: GET /admin/relatorios/<tabela>.<csv|xlsx>
  W->>X: linhas → CSV (; + BOM) ou XLSX sem dependência, fórmula neutralizada
  W->>AU: relatório exportado (quem, tabela, filtros)
  W-->>U: arquivo (Content-Disposition: attachment)
```

## 5. Modelo de dados (resumo por área, com a migração)

Migrações em `helpdesk/db/migracoes/` (ADR 0005). Datas em UTC (`AAAA-MM-DD HH:MM:SS`), convertidas só na tela.
`migracoes` registra o que foi aplicado.

| Área | Tabelas (colunas novas entre parênteses) | Migração |
|---|---|---|
| Base da V1 | `chamados`, `equipamentos`, `chamado_mais_um`, `usuarios` | 0001 |
| Auditoria | `auditoria` (somente-inclusão, hash encadeado) | 0002 |
| Exclusão lógica e anexos | `chamados` (`excluido_em`, `excluido_por`), `anexos`; cópia dos anexos antigos | 0003, 0004 |
| Portal do colaborador | `colaboradores`, `codigos_acesso`, `mensagens`, `leituras`, `artigos`, `artigo_imagens`, `artigo_votos`, `avisos`; `chamados` (categoria, avaliação, reaberturas, novidade...) | 0005; rascunhos de artigos 0006 |
| Console do TI | `chamados` (prioridade, responsável, 1ª resposta, causa, mesclado/dividido, alertas de SLA), `sla_pausas`, `sla_politicas`, `feriados`, `configuracoes`, `seguidores`, `tempo_gasto`, `filtros_salvos`, `macros`, `regras`, `regra_execucoes`, `aviso_equipamentos`, `tarefas_execucao`, `eventos_ti` | 0007 |
| Busca | `busca_chamados` (FTS5, opcional) | 0008 |
| Inventário | `equipamentos` (patrimônio, fornecedor, NF, custo, compra, vida útil), `equipamento_anexos`, `equipamento_movimentos`, `manutencao_planos`, `manutencao_registros`, `suprimentos`, `suprimento_movimentos` | 0009 |
| Segurança do TI | `usuarios` (e-mail, TOTP, convite, desativação), `codigos_recuperacao`, `sessoes`, `bloqueios` | 0010 |
| Configurações e LGPD | `config_versoes`; `chamados.anonimizado_em` | 0011 |
| Grupos | `grupos`, `grupo_membros`; `chamados.grupo_id` | 0012 |
| Agente | `agente_registros`, `dispositivos`, `agente_nonces`, `dispositivo_mudancas`, `dispositivo_alertas`, `agente_versoes`, `agente_chave_servidor` | 0013 |
| Ações remotas | `acoes_remotas` (índice "uma alteração de rede por vez") | 0014 |
| Notificações | `notificacoes`, `notificacoes_dedup`, `notificacoes_internas`; `notif_prefs` em `colaboradores` e `usuarios` | 0015 |
| Relatórios (fase 08) | nenhuma tabela nova; a configuração "Custos e troca" é uma seção versionada (`config_versoes`) | — |

```mermaid
erDiagram
  chamados ||--o{ chamado_mais_um : "+1"
  chamados ||--o{ anexos : "arquivos"
  chamados ||--o{ mensagens : "conversa e nota interna"
  chamados ||--o{ sla_pausas : "pausas"
  chamados ||--o{ tempo_gasto : "minutos"
  equipamentos ||--o{ chamados : "equipamento_codigo"
  equipamentos ||--o{ equipamento_movimentos : "movimentação"
  equipamentos ||--o{ suprimento_movimentos : "trocas de toner"
  dispositivos }o--o| equipamentos : "vínculo"
  dispositivos ||--o{ acoes_remotas : "fila"
  colaboradores ||--o{ chamados : "email"
  usuarios ||--o{ sessoes : "aparelhos"
  grupos ||--o{ grupo_membros : "membros"
  avisos ||--o{ chamados : "incidente"
```

## 6. Tarefas em segundo plano

Só quando o serviço roda pelo `app.py` (nunca nos testes). Duas threads no mesmo processo (`helpdesk/tarefas.py`):

| Thread / tarefa | Frequência | O que faz | Trava |
|---|---|---|---|
| `helpdesk-notificacoes` | a cada 5 s (ou acordada) | envia a fila de e-mail/WhatsApp, retentativa | reserva atômica por linha |
| `helpdesk-tarefas`: encerrar resolvidos | 1/min | "Resolvido" sem resposta há `FECHAR_RESOLVIDO_DIAS` vira encerrado | transação |
| alertas de SLA, preventiva, estoque | 1/min | mensagens agrupadas para o TI (urgente: estourado/crítico) | `sla_alertas` por chamado |
| `limpar_eventos` | 1/dia | limpa a fila do painel ao vivo | `tarefas_execucao` |
| backup diário | 1/dia a partir de 01:30 | cópia do banco, espelho de uploads, âncora da auditoria, retenção `BACKUP_DIAS` | `tarefas_execucao` |
| `limpar_sessoes` | 1/dia | sessões e bloqueios antigos | `tarefas_execucao` |
| `lgpd_retencao` | 1/dia | anonimiza encerrados há mais de N meses (0 = desligado) | `tarefas_execucao` |
| `agente_nonces`, `agente_offline`, `acoes_expirar` | 10 min / 60 min / 1 min | anti-replay, alerta "sem contato", ações não entregues/sem resposta | `tarefas_execucao` |
| `notificacoes_limpar`, `resumo_diario` | 1/dia; `RESUMO_HORA` | limpa fila/sino antigos; resumo do TI | `tarefas_execucao` |
| `entrada_email` | a cada 2 min, só com `EMAIL_ENTRADA_MODO` ligado | lê a caixa IMAP | `tarefas_execucao` |

Cada tarefa reserva a vez no banco (`tarefas_execucao`): produção e teste usam bancos diferentes e rodam cada uma a
sua; duas instâncias no mesmo banco não repetem e-mail. A tela **Admin › Sistema** mostra a última execução de cada
uma e marca as paradas há mais de 2 dias.

## 7. Segurança (resumo)

Permissões: matriz única, negar por padrão, checadas no servidor (ADR 0002). Sessões no servidor (revogáveis),
cookie `HttpOnly`/`SameSite=Lax`/`Secure` (com HTTPS), CSRF em todo POST autenticado, CSP sem `unsafe-inline` em
script, `no-store`. TI com senha forte + TOTP (obrigatório para admin), bloqueio progressivo, reautenticação para o
sensível. Auditoria encadeada por hash com âncora diária. Agente e ações: Ed25519 nos dois sentidos, catálogo fechado.
Modelo de ameaças completo em [`seguranca.md`](seguranca.md).
