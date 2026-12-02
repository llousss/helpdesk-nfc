# Segurança do HelpDesk — modelo de ameaças (STRIDE)

> Criado na fase 04 e revisado até a fase 08 (12/11/2026). Referência: OWASP ASVS nível 2 e OWASP Top 10. Revisar a
> cada fase que abre uma superfície nova (fase 05: agente; 06: ações remotas; 07: WhatsApp/e-mail de entrada;
> 08: relatórios, exportações e cartaz).

## 1. O que protegemos

| Ativo | Por quê |
|---|---|
| Contas do TI (senha, app autenticador, sessões) | abrem a fila, o inventário, a auditoria e, na fase 06, ações remotas nas máquinas |
| Dados pessoais dos colaboradores (nome, e-mail, setor, textos e fotos dos chamados) | LGPD |
| Auditoria | prova de quem fez o quê; precisa detectar adulteração |
| Configurações (SLA, domínios de e-mail, endereço das etiquetas, segurança) | mudam o comportamento do sistema para todos |
| Banco `helpdesk.db`, anexos e backups | tudo acima em disco |

## 2. Quem ataca

| Ator | Acesso | O que quer |
|---|---|---|
| **Alguém no Wi-Fi** (visitante, motorista, aparelho comprometido) | rede, sem conta | ler senha/cookie em trânsito, adivinhar senha, abrir chamado falso em massa |
| **Colaborador curioso** | conta do portal (código por e-mail) | ver chamado dos outros, virar TI, mexer em configuração |
| **Técnico mal-intencionado** | conta de técnico | apagar rastro, virar admin, ver dados pessoais além do necessário, ação remota de alto risco |
| **Máquina com malware** | navegador de alguém logado, ou a rede | roubar sessão, fazer ações em nome da pessoa (CSRF), varrer a rede |
| (fora do escopo do app) **Administrador do servidor** | arquivo do banco e backups | — confiamos nele; a auditoria só detecta, não impede (ver riscos aceitos) |

## 3. STRIDE — ameaça, proteção, onde está

### S — Falsificação de identidade
| Ameaça | Proteção | Onde |
|---|---|---|
| Adivinhar a senha do TI | mínimo 12, lista local de senhas vazadas/comuns, sem senha baseada em login/nome/empresa; bloqueio progressivo por conta (5 falhas → 1, 2, 4… até 15 min) e por IP (20 → até 60 min), no banco; mensagem igual para usuário que não existe | `seguranca/senhas.py`, `servicos/bloqueio.py` |
| Senha vazada/reutilizada | **app autenticador (TOTP)** obrigatório para administrador e opcional/obrigatório (configuração) para técnico; código não reutilizável (janela ±30 s, passo gravado) | `seguranca/totp.py`, `servicos/dois_fatores.py` |
| Força bruta dos 6 dígitos | o código conta no mesmo bloqueio progressivo; a etapa do código expira em 5 min e exige a senha antes | `web/publico` (`/login/codigo`) |
| Perdeu o celular | 10 códigos de recuperação (só hash no banco, cada um vale uma vez, uso auditado); outro admin redefine (com reautenticação + motivo); último recurso `python usuarios.py redefinir-app` no servidor | `servicos/dois_fatores.py`, `usuarios.py` |
| Login do `.env` esquecido ativo | só vale enquanto não há administrador ativo; vira admin e já cai no cadastro do app | `servicos/contas.py` |
| Colaborador se passando por outro | código de uso único por e-mail, limite de tentativas (fase 02) | `servicos/acesso.py` |
| IP forjado (`X-Forwarded-For`) para escapar do bloqueio | `X-Forwarded-*` só valem quando a conexão vem do próprio proxy (`PROXY_IPS`) | `seguranca/proxy.py` |
| Convite interceptado | link de uso único (hash no banco), 72 h, só para e-mail informado; reenviar invalida o anterior | `servicos/contas.convidar` |

### T — Adulteração
| Ameaça | Proteção | Onde |
|---|---|---|
| Editar/apagar a auditoria | somente-inclusão (gatilhos), cadeia de hash, verificação na tela ("alterada a partir do registro X"), âncora diária fora do banco | `servicos/auditoria.py`, `servicos/backup.py` |
| Mudar configuração sem rastro | toda gravação vira versão + linha de auditoria na mesma transação; restaurar = nova versão | `servicos/configuracoes.py` |
| CSRF (site malicioso aberto por alguém logado) | token por sessão em todo POST autenticado; `SameSite=Lax`; CSP `form-action 'self'` | `seguranca/csrf.py`, `seguranca/cabecalhos.py` |
| Upload malicioso | conteúdo validado pela assinatura, tamanho limitado, `Content-Disposition` seguro (fases 01/02) | `servicos/anexos.py` |
| Injeção de SQL | só consultas parametrizadas nos repositórios | `db/repositorios/` |

### R — Repúdio
| Ameaça | Proteção |
|---|---|
| "Não fui eu" | auditoria com usuário, papel, IP real (via proxy confiável), antes/depois; logins (ok/falha/etapa), reautenticação, sessões encerradas, exportações e anonimizações (com motivo) |
| Admin age e some com o rastro | auditoria encadeada + âncoras; ações de admin sobre si mesmo são barradas (desativar/rebaixar a si) |

### I — Vazamento de informação
| Ameaça | Proteção | Situação |
|---|---|---|
| Senha/cookie lidos no Wi-Fi (HTTP) | **HTTPS interno** pelo proxy reverso, cookie `Secure`, HSTS depois de validar | **no ar**; HSTS ainda desligado (ADR 0006) |
| Colaborador ver chamado alheio | `pode(usuario, acao, recurso)` com regra de dono no servidor (fase 01/02) | ok |
| Auditoria mostra senha digitada no campo do usuário | login inexistente vai mascarado (`an*(9)`) | ok |
| Exportação de dados pessoais (LGPD) | só admin, com reautenticação e motivo auditado | ok |
| Planilhas da fila, Ranking e Relatórios | permissão da tela no servidor; cada download auditado (`relatorio.exportar`, com filtros e nº de linhas); ver "Fase 08" abaixo | ok |
| Retenção além do necessário | anonimização automática configurável (padrão desligado até o responsável pelo TI definir o prazo) | ok |
| Página com dado sensível em cache | `Cache-Control: no-store` em tudo menos `/static` | ok |

### D — Negação de serviço
| Ameaça | Proteção | Risco aceito |
|---|---|---|
| Bloquear o login do admin de propósito | teto de 15 min por conta; admin desbloqueia na Equipe | sim: alguém na rede pode atrasar um login por até 15 min |
| Encher o disco com anexos | limite por envio (`MAX_UPLOAD_MB`) e anti-abuso do formulário | parcial |
| Flood de chamados anônimos | limite por IP no formulário e na etiqueta (fase 01/02) | parcial (rede interna) |

### E — Elevação de privilégio
| Ameaça | Proteção | Onde |
|---|---|---|
| Rota nova sem checagem | negar por padrão; app não sobe com rota sem `@exige`/`@publica`; teste da matriz cada rota × papel | `seguranca/permissoes.py` |
| Técnico vira admin | só admin muda perfil, **com reautenticação** (senha + código, 5 min, presa à sessão) | `web/admin/equipe.py` |
| Sessão roubada usada para ação sensível | reautenticação para mudar perfil, redefinir app de outra pessoa, ver/exportar auditoria, exportar/anonimizar dados pessoais e (fase 06) ação remota de alto risco | `seguranca/reautenticacao.py` |
| Sessão roubada que continua valendo | sessões no servidor: listáveis e revogáveis (pela pessoa e pelo admin), inatividade (`SESSAO_HORAS`), prazo máximo de 7 dias, caem ao trocar senha/perfil/desativar/redefinir app; aviso por e-mail de login de admin de IP/navegador novo | `servicos/sessoes.py` |
| Sessão que ainda deve o app autenticador | não tem identidade nenhuma (`usuario_ti()` é None): só abre o cadastro do app | `seguranca/sessao.py` |

## 4. Riscos aceitos (decidir/revisar com o responsável pelo TI)

1. **HTTPS no ar, HSTS ainda desligado.** Quem digita `http://` é redirecionado (308), mas o
   primeiro pedido ainda sai em claro e um atacante no Wi-Fi poderia interceptá-lo até o HSTS ser ligado.
   Etiquetas `/e/`, `/static` e a API do agente seguem em http por
   decisão (itens 5 e 8). Ação remota só por https (`ACOES_EXIGEM_HTTPS=1`).
2. **Segredo do TOTP em texto no banco.** Quem lê o `helpdesk.db` já tem hashes de senha e pode criar sessão direto
   no banco; cifrar o segredo com uma chave no mesmo servidor não muda isso. A proteção é o acesso ao servidor e aos
   backups (pasta só do TI).
3. **Âncoras da auditoria no mesmo servidor.** Detectam quem recalcula a cadeia pelo app/banco, não um administrador
   da máquina que reescreva também as âncoras. Melhoria futura: mandar o hash do dia por e-mail ou para o backup fora
   do servidor.
4. **Bloqueio por conta pode ser usado para atrasar um login** (teto de 15 min, desbloqueio pela Equipe).
5. **Etiquetas em `http://`** continuam funcionando em http (só a página da etiqueta e o formulário de abrir chamado,
   sem login) para não quebrar o que já está impresso; o resto vai para https.
6. **Senhas antigas mais curtas que 12** valem até a próxima troca (a regra nova vale em toda troca/criação).
7. A lista de senhas vazadas é **pequena e local** (sem internet no servidor). Pode ser trocada por uma maior
   (`seguranca/senhas_comuns.txt`) sem mudar código.

8. **Agente das máquinas (fase 05)** — ADR 0012, `docs/agente.md`:
   - *Falsificação*: pedido sem assinatura Ed25519 da chave registrada, com relógio fora de ±5 min ou nonce repetido
     é recusado (401); máquina revogada recebe 403. O registro exige código do admin (único 24 h ou lote revogável;
     no banco só o hash) e prova de posse da chave nova.
   - *Adulteração no caminho*: toda resposta da API é assinada pela chave do servidor e presa ao nonce do pedido; o
     agente recusa resposta sem assinatura válida (mesmo em HTTP).
   - *Atualização = execução remota*: pacote só vale com assinatura da chave de **publicação**, que fica fora do
     servidor; o agente confere com a pública embutida, mais SHA-256/tamanho, só versão maior, sem zip slip, com
     volta automática em 15 min. Risco aceito: se a privada de publicação vazar, trocar exige reinstalar à mão.
   - *Vazamento*: inventário em HTTP na LAN pode ser lido por quem estiver no Wi-Fi até o HTTPS interno; o agente
     usa a URL https quando configurada. Usuário logado desligado por padrão. Dados só para técnico/admin.
   - *Negação de serviço*: limites de tamanho (32 KB / 1 MB) e de frequência por máquina e por IP; tudo validado e
     cortado antes de gravar.
   - *Risco aceito*: quem tiver acesso de administrador à máquina pode ler a chave (DPAPI do SYSTEM) e se passar por
     ela; o estrago é mandar inventário falso daquela máquina (revogar resolve).

9. **Ações remotas (fase 06)** — ADR 0013, `docs/agente.md` (seção Ações remotas):
   - *Execução de algo fora do catálogo*: não existe ação genérica; o agente só conhece as 10 ações do catálogo,
     recusa ação desconhecida e parâmetro a mais, revalida tipos/faixas/IPs (só IP privado) e os scripts são fixos
     (só MAC e IPs reescritos pelo `ipaddress` entram neles; mensagem via `WTSSendMessageW`, sem linha de comando).
   - *Comando forjado ou adulterado*: assinatura Ed25519 da chave do servidor sobre o JSON canônico inteiro; destinado
     ao id da máquina; o agente recusa assinatura de outra chave, alteração de qualquer campo, comando de outra
     máquina.
   - *Reaproveitar comando (replay)*: id aleatório de 128 bits marcado como usado ANTES de executar e guardado até
     vencer; validade de 10 min (máx. 15) e folga de relógio de 5 min; resposta à entrega presa ao nonce do pedido.
   - *Sessão roubada pedindo ação*: HTTPS obrigatório para pedir (`ACOES_EXIGEM_HTTPS`), permissão por risco
     conferida no servidor a cada pedido, reautenticação (senha + TOTP, 5 min) para rede e desinstalar, motivo
     obrigatório, tudo auditado; técnico não pede alto risco (403).
   - *Trocar IP de outra máquina / derrubar a rede*: o comando é assinado para um dispositivo; o estado só é aceito
     do próprio dispositivo (404); o servidor valida sub-rede, reservados, DHCP, gateway e conflito; o agente faz
     ping/ARP; uma troca por vez no sistema; "confirme ou volta" pelo IP novo (o servidor confere a origem) e volta
     ao subir se o processo morrer no meio.
   - *Emergência*: chave geral (desligar sem reautenticação; cancela a fila; o agente recusa qualquer comando em
     ~1 min), `"acoes": false` por máquina, `AGENTE_MODO=desligado` no servidor.
   - *Risco aceito*: quem dominar o **servidor** (chave do servidor) consegue pedir ações do catálogo para todas as
     máquinas (pior caso: reiniciar, trocar IP privado com volta automática, desinstalar o agente), mas não executar
     código. Um comando entregue segundos antes de desligar a chave geral ainda pode rodar.

### Fase 07 — notificações, WhatsApp e e-mail de entrada

| Ameaça | Proteção |
|---|---|
| HelpDesk virar disparador de e-mail/WhatsApp para terceiros | e-mail só para `EMAIL_DOMINIOS` (ou conta confirmada); WhatsApp só para quem tem conta, ligou o canal e informou o celular; textos fixos do sistema |
| Teste disparar mensagem real | `EMAIL_MODO=log`/`WPP_MODO=log`; `WPP_MODO=enviar` vira `log` se o e-mail não está em `smtp` |
| Token do gateway vazar | só `127.0.0.1`/`localhost` em `WPP_GATEWAY_URL`; token próprio, revogável, só a rota do HelpDesk; nunca no log |
| E-mail forjado entrar no chamado | token HMAC (chamado + destinatário) no assunto, remetente = destinatário = dono, `Authentication-Results` do provedor (`EMAIL_ENTRADA_AUTHSERV`) com `dmarc=pass` do domínio do From ou DKIM alinhado (assinatura de outro domínio não vale); respostas automáticas ignoradas; leitura **desligada** por padrão |
| Abuso pela abertura por e-mail | desligada por padrão; só `EMAIL_DOMINIOS`; 8 chamados/h por pessoa; 2 MB; só texto |
| Fórmula maliciosa na planilha exportada | texto começando com `= + - @` ganha apóstrofo; exportação auditada; só `relatorio.operacional` |
| Link de phishing no botão do e-mail | o botão "Abrir o chamado" é montado pelo sistema, nunca tirado do texto do chamado |
| Sino levar a site externo | link guardado é caminho interno; redireciona só para `/...` (sem `//`) |
| `/saude` expor dados | só números da fila, versão e esquema; nada de nome, e-mail ou texto |

### Fase 08 — relatórios, exportação e cartaz

| Ameaça | Proteção | Onde |
|---|---|---|
| Técnico ver o que é só do admin (custo, carga dos colegas, comentários) | Hoje, Onde dói, Desempenho e Ranking com `relatorio.operacional`; Inventário e custo com `relatorio.todos` (só admin); em Desempenho, carga por técnico e comentários só são calculados com `relatorio.todos`; na exportação, tabela marcada "restrita" sem `relatorio.todos` = 403 — tudo no servidor, não só escondido na tela | `seguranca/permissoes.py`, `web/ti/relatorios.py`, `servicos/relatorios.py` (`TABELAS`) |
| Avaliação/comentário virar exposição de pessoa | comentários das avaliações e "carga por técnico" só para admin; carga mostrada como volume (sem ordenar por "melhor", sem tempo por pessoa) — ADR 0015 | `web/ti/relatorios.py` |
| **Vazamento por planilha** (arquivo baixado circula fora do sistema) | só quem vê a aba baixa; cada download vai para a auditoria (`relatorio.exportar`: quem, tabela, formato, filtros, nº de linhas); as tabelas agregadas não levam e-mail do colaborador | `servicos/exportar.py`, auditoria |
| **Injeção de fórmula** (texto de chamado `=HYPERLINK(...)` executado no Excel) | célula de texto que começa com `=`, `+`, `-`, `@`, tab ou CR ganha um apóstrofo; XLSX escreve texto como texto (inlineStr) | `servicos/exportar.py` |
| Filtro manipulado na URL (período gigante, setor inexistente, SQL) | filtros validados e limitados no servidor; consultas parametrizadas; formato só `csv`/`xlsx` (outro = 404) | `web/ti/relatorios.py`, `db/repositorios/` |
| Gráfico com texto do usuário quebrando a página (XSS no SVG) | SVG gerado no servidor pelo template com autoescape do Jinja; nenhum JS de gráfico; CSP sem `unsafe-inline` em script | `templates/` |
| **Cartaz**: parâmetros da URL (`setor`, `contato`, `tamanho`) usados para injetar HTML ou um link falso | `setor` e `contato` sem caracteres de controle e cortados (40/60), escapados pelo Jinja; `tamanho` só `m`/`g`; o QR e o endereço impresso vêm de `URL_ETIQUETAS` (configuração), nunca da URL; rota exige `etiqueta.imprimir` | `web/ti/cartaz.py` |
| Homologação com cópia do banco real em http (outra porta) | a instância de teste copia o banco e o `.env` de produção; acesso só da rede interna e do TI; todos os modos em log/desligado; parar ao terminar | painel do servidor |

Riscos aceitos da fase 08: o arquivo exportado, depois de baixado, fica sob responsabilidade de quem baixou (a
auditoria registra o download, não o que acontece depois); o comentário de avaliação é texto livre do colaborador e
pode conter dado pessoal — por isso só o admin vê.

## 5. Checklist ao mexer em autenticação

- Nova rota sensível? `@exige(...)` + `@exige_reautenticacao` quando for irreversível/alto risco.
- Novo dado pessoal? Entra na exportação e na anonimização (`servicos/privacidade.py`).
- Nova configuração? Pela tela, versionada e auditada — nada de segredo em tela.
- Nova planilha/exportação? `servicos/exportar.gerar` (nunca CSV montado à mão), mesma permissão da tela e
  `auditar(..., 'relatorio.exportar', ...)` com os filtros. (A exportação do inventário,
  `/admin/equipamentos/exportar.csv`, da V1, protege contra fórmula mas ainda não é auditada.)
- Rodar `pytest`, `security-review` e uma revisão adversarial focada em autenticação.
