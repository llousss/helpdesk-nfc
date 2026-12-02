# Notificações e integrações (fase 07)

Como o HelpDesk avisa as pessoas e por quais canais.

## Visão geral

```mermaid
flowchart LR
    R[Regras: abrir, responder,<br>mudar status, alertas] -->|Mensagem + evento + chamado| C[correio.enviar<br>depois do commit]
    C --> F[central.enfileirar<br>preferências, dedup, agrupamento]
    F -->|e-mail / WhatsApp| Q[(notificacoes<br>fila persistente)]
    F -->|sino| S[(notificacoes_internas)]
    Q --> W[tarefa de envio<br>a cada 5 s]
    W --> E[SMTP<br>ou log]
    W --> G[wpp-gateway<br>ou log]
    W -->|erro| Q
```

1. Toda regra de negócio devolve `Mensagem`s (o texto de sempre + o **evento** e o **chamado**); a rota chama
   `correio.enviar(msgs)` **depois do commit** (nunca avisa algo que não foi gravado).
2. A **central** (`helpdesk/servicos/central.py`) escolhe os canais pelas preferências da pessoa, **deduplica**
   (a mesma mensagem pedida de novo em 10 min é ignorada) e **agrupa**: enquanto um aviso do mesmo canal, pessoa e
   chamado ainda está na fila, a novidade entra nele e a saída é adiada para 3 min depois da última novidade (no máximo
   10 min depois da primeira). "Assumiu, respondeu e concluiu" em sequência = **um** e-mail
   (`Chamado #12 Concluído (+2 novidades)`) e **um** WhatsApp.
3. A **tarefa de envio** (thread do serviço) manda o que venceu, uma mensagem por vez, com reserva atômica no banco
   (duas instâncias no mesmo banco nunca mandam duas vezes). Falhou: tenta de novo em 1, 5, 15, 60 e 180 min; depois
   disso a mensagem fica **desistida** e aparece em **Admin › Sistema › Notificações**, com "Tentar de novo" e
   "Descartar". Erro permanente (destinatário recusado, template não aprovado) desiste na hora.
4. Saem na hora, sem agrupar: o código de acesso, convite e aviso de login de administrador (urgentes, ignoram o
   silêncio), a confirmação de abertura e o aviso de chamado novo para o TI.

## Canais

| Canal | Para quem | Modo de teste | Liga como |
|---|---|---|---|
| **E-mail** | colaborador (com ou sem conta) e TI | `EMAIL_MODO=log`: só registra destinatário e assunto | já ligado (`EMAIL_MODO=smtp` em produção) |
| **WhatsApp** | só colaborador **com conta** que ligou WhatsApp em Preferências e informou o celular | `WPP_MODO=log`: só registra (os 4 últimos dígitos) | `WPP_MODO=enviar` + token do gateway (abaixo) |
| **Sino** | TI (por login) e colaborador com conta (por e-mail) | sempre grava (é interno) | já ligado |

Regras que não mudam com nenhuma preferência:
- o **código de acesso** e os e-mails de **conta** (convite, login novo de administrador) sempre saem por e-mail;
- a **caixa do TI** (`EMAIL_ADMIN`) recebe o mesmo de antes (chamado novo, 3 pessoas afetadas, resposta/reabertura
  do colaborador, alertas) — é da equipe, não de uma pessoa;
- quem **não tem conta** no portal recebe só e-mail, como antes da fase 07 (e só dentro de `EMAIL_DOMINIOS`);
- **WhatsApp nunca sai de uma instância de teste**: além do `WPP_MODO=log` do teste, o HelpDesk trata `WPP_MODO=enviar`
  como `log` sempre que o `EMAIL_MODO` não for `smtp` (proteção contra `.env` de produção copiado para o teste).

### E-mail

- Versão **texto + HTML** (uma coluna até 600 px, fonte do sistema, contraste AA, `lang="pt-BR"`, botão "Abrir o
  chamado", sem imagem externa nem rastreador). O link do botão é montado pelo sistema (portal ou painel + nº do
  chamado), nunca tirado do texto, que pode ter link escrito pelo usuário. O texto é o mesmo nas duas versões.
- Assunto sempre com o **nº do chamado**; o link vai direto para o chamado no portal (ou no painel, para o TI).
- Cabeçalhos `Auto-Submitted: auto-generated` e `X-Auto-Response-Suppress: All` (respostas automáticas de férias
  não voltam para a caixa).
- Os textos de abertura continuam editáveis em **Admin › Configurações › Textos dos e-mails**.

### Preferências

**Colaborador** (Preferências, no portal): as chaves gerais de **E-mail** e **WhatsApp** (como antes) + uma tabela
"o que avisar, e por onde" com Chamado recebido, Em atendimento, Resposta do TI, Resolvido e Incidente × E-mail /
WhatsApp / Sino, e o **horário de silêncio** (ex.: 22:00–07:00: nada de e-mail/WhatsApp; chega tudo junto quando
acabar). Padrão: e-mail e sino para tudo; WhatsApp só para resposta e resolvido.

**TI** (sino › Notificações): Chamado novo, Resposta do colaborador (só de quem atende ou segue o chamado; sem
responsável, todos), Várias pessoas afetadas, Prazo (SLA) × Sino / E-mail da própria conta; **resumo diário** por
e-mail (`RESUMO_HORA`, padrão 07:30: abertos, fora do prazo, avaliações ruins das últimas 24 h) e horário de silêncio.

**Alertas de SLA**: e-mail **imediato** (urgente) para a caixa do TI só quando o prazo **estourou** ou o chamado é de
prioridade **Crítica**. "Perto de estourar" de prioridade não crítica vai só para o sino (e aparece no resumo).
Preventivas e estoque baixo continuam no e-mail do TI, sem urgência.

### WhatsApp (wpp-gateway)

O HelpDesk não fala com a Meta: manda para o `wpp-gateway` da empresa (mesma máquina, `http://127.0.0.1:8091`),
com **token próprio** (cada sistema interno tem o seu).

Contrato esperado do gateway (a rota fica no gateway, fora deste repositório):

```
POST /interno/helpdesk/mensagens
X-Painel-Token: <WPP_HELPDESK_TOKEN>
{
  "telefone": "5511912345678",
  "texto": "Suporte TI · chamado #12\nNova resposta do TI.\nVer: https://suporte.empresa.exemplo/chamado/12",
  "referencia": "helpdesk:345",
  "template": {"nome": "helpdesk_atualizacao", "parametros": ["Ana", "#12", "Nova resposta do TI."]}
}
→ 200 {"wamid": "...", "via": "texto" | "template"}
→ 400/404/409/422 {"erro": "..."}  recusado (telefone inválido, template não aprovado): o HelpDesk não repete
→ 401/403/5xx                       configuração ou serviço fora: o HelpDesk tenta de novo mais tarde
```

O gateway decide: dentro da janela de 24 h da última mensagem da pessoa, manda o `texto`; fora dela, o **template
aprovado** com os `parametros`. O token só libera essa rota. `WPP_GATEWAY_URL` só aceita
`127.0.0.1`/`localhost` (o token nunca sai da máquina).

### Sino

Ícone de sino na barra (TI e portal) com o número de não lidas. Novidades seguidas do mesmo chamado em 30 min viram
um item só ("3 novidades"). Abrir o item marca como lido e leva ao chamado (só caminhos internos). Itens lidos somem
depois de 90 dias.

## Integrações

- **Painel do servidor**: `GET /saude` (sem login, sem redirecionamento para https) responde 200 com `ok`, versão
  publicada, banco/esquema e os números da fila (`pendentes`, `falhas`, `espera_min`, `enviadas_24h`) e 503 se o
  banco não abre ou o esquema está atrasado. Fila com falha não derruba o health: vai em `avisos`. Nenhum nome,
  e-mail ou texto de chamado sai ali. O contrato `usuarios.py json` não mudou.
- **Planilhas**: Ranking (Excel/CSV) e a fila de chamados com os filtros da tela (botão **Planilha**). CSV com `;` e
  BOM (o Excel em português abre direto); XLSX gerado pelo próprio app (sem dependência nova). Texto que começa com
  `= + - @` ganha um apóstrofo (o Excel não executa fórmula vinda de um chamado). Cada exportação vai para a auditoria.
- **E-mail de entrada** (respostas e abertura por e-mail): pronto e **desligado** (`EMAIL_ENTRADA_MODO=desligado`).
  Ver abaixo.
- **Banco do ERP**: nenhuma integração.

### E-mail de entrada (desligado até combinar)

Com `EMAIL_ENTRADA_MODO=ler`, a cada 2 min o serviço lê as mensagens **não lidas** da caixa dedicada (IMAP com SSL):

- **Resposta a um aviso** vira mensagem no chamado, como se a pessoa tivesse escrito no portal. Só vale se o assunto
  traz o token `[#12-1a2b3c4d5e]` (HMAC da `SECRET_KEY` com o chamado e o destinatário; a central põe o token nos
  e-mails ao colaborador **só** quando a leitura está ligada), se o remetente é esse mesmo destinatário e é o dono do
  chamado, e se o servidor de e-mail autenticou o remetente: o primeiro `Authentication-Results` tem de ser do
  provedor (`EMAIL_ENTRADA_AUTHSERV`) e trazer `dmarc=pass` com `header.from` igual ao domínio do From, ou `dkim=pass`
  assinado pelo próprio domínio do From (assinatura de outro domínio não vale). O texto citado ("Em ... escreveu:", linhas com `>`) é cortado.
- **E-mail novo** (sem token) abre chamado se `EMAIL_ABRE_CHAMADO=1`, só de domínio de `EMAIL_DOMINIOS`, com o mesmo
  limite do portal (8 por hora por pessoa). Assunto + texto viram a descrição; origem "por e-mail".
- Ignorados: respostas automáticas (férias, "não entregue", listas: `Auto-Submitted`, `Precedence`, relatório de
  entrega, remetente vazio, assunto típico), e-mails do próprio HelpDesk, maiores que 2 MB. Anexos do e-mail não
  entram nesta versão.
- `EMAIL_ENTRADA_MODO=log`: lê **sem marcar como lida** e só escreve no log o que faria (bom para homologar).

## Configuração (`.env`)

| Chave | Padrão | Para quê |
|---|---|---|
| `WPP_MODO` | `desligado` | `desligado`, `log` ou `enviar` |
| `WPP_GATEWAY_URL` | `http://127.0.0.1:8091` | só `127.0.0.1`/`localhost` |
| `WPP_HELPDESK_TOKEN` | vazio | token próprio do HelpDesk no gateway (32+) |
| `WPP_TEMPLATE` | `helpdesk_atualizacao` | template aprovado na Meta |
| `EMAIL_ENTRADA_MODO` | `desligado` | `desligado`, `log` ou `ler` |
| `IMAP_HOST`, `IMAP_PORTA`, `IMAP_USUARIO`, `IMAP_SENHA`, `IMAP_PASTA` | `imap.gmail.com`, `993`, —, —, `INBOX` | caixa dedicada |
| `EMAIL_ABRE_CHAMADO` | `0` | e-mail novo na caixa abre chamado |
| `EMAIL_ENTRADA_AUTHSERV` | `mx.google.com` | quem carimba o `Authentication-Results` na caixa (só esse cabeçalho vale) |
| `RESUMO_HORA` | `07:30` | horário do resumo diário do TI |
