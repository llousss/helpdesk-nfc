# HelpDesk com etiqueta NFC

[![testes](https://github.com/llousss/helpdesk-nfc/actions/workflows/testes.yml/badge.svg)](https://github.com/llousss/helpdesk-nfc/actions/workflows/testes.yml)

HelpDesk do TI em Flask + SQLite em que cada equipamento tem uma etiqueta NFC/QR e um agente Windows reporta a saúde da máquina.

> Cópia anonimizada de um sistema em produção numa transportadora: nomes, dados e endereços foram trocados; a lógica
> é a original.

## O problema

Os pedidos para o TI chegavam por e-mail, WhatsApp, ligação e conversa no corredor, quase nunca dizendo qual era o
equipamento ("a impressora não imprime" podia ser qualquer uma do prédio). Quando algo parava, várias pessoas
avisavam o mesmo problema, cada uma por um canal. O TI também não tinha lista de equipamentos, prazo de atendimento
combinado nem como saber, de longe, se uma máquina estava com o disco cheio ou sem antivírus.

## Como funciona

```mermaid
flowchart LR
    E[Etiqueta NFC/QR<br>/e/TI-0042] --> P[Portal do colaborador<br>código de 6 dígitos por e-mail]
    P --> C[Chamado ligado ao equipamento<br>ou +1 num chamado aberto]
    C --> F[Fila do TI<br>SLA em horário comercial]
    F --> A[Agente Windows<br>ação do catálogo, assinada]
    A --> F
    F --> N[Avisos<br>e-mail, WhatsApp, sino]
```

- A etiqueta guarda o link `URL_ETIQUETAS/e/<código>`; aproximar o celular (NFC) ou ler o QR abre a página daquele
  equipamento, com os chamados já abertos para ele.
- O colaborador entra sem senha: recebe um código de 6 dígitos no e-mail (o banco guarda só o HMAC). Se já existe
  chamado aberto para o mesmo equipamento, a página oferece "+1" em vez de abrir outro.
- O agente roda como serviço do Windows, manda sinal de vida a cada 1 min e inventário a cada 4 h, e busca na API
  (`/api/agente/v1`) as ações pedidas pelo TI. Não abre porta na máquina: só faz conexões de saída.
- Toda mensagem entre servidor e agente é assinada com Ed25519; cada comando vale 10 min e tem id de uso único.
- Notificações passam por uma fila no SQLite (`helpdesk/servicos/central.py`) com deduplicação e agrupamento, e uma
  thread envia por SMTP, pelo gateway de WhatsApp ou só no log.

## Telas

Capturas do sistema rodando localmente com o banco gerado por `scripts/dados_ficticios.py` (pessoas, equipamentos e chamados fictícios), logado como técnico.

![Página da etiqueta](docs/telas/etiqueta.png)
*Página aberta pela etiqueta NFC/QR: o equipamento já vem identificado e o colaborador escolhe o problema.*

![Fila do TI](docs/telas/fila.png)
*Fila do TI com contadores de SLA, abas por situação e lista de chamados.*

![Chamado](docs/telas/chamado.png)
*Chamado com prazos de 1ª resposta e resolução, ações e a ficha do equipamento ao lado.*

## Decisões técnicas

As 15 decisões estão registradas em [`docs/decisoes/`](docs/decisoes/README.md). As principais:

- **Ações remotas só de um catálogo fechado** — não existe "rodar comando"; se uma conta do TI for roubada, o estrago
  possível fica limitado a ações conhecidas (reiniciar spooler, renovar IP, mensagem na tela...). O agente revalida
  parâmetros e recusa o que não está no catálogo dele, mesmo assinado (ADR 0013).
- **Ed25519 nos dois sentidos, agente sem porta aberta** — pedido do agente e resposta do servidor são assinados,
  com nonce e janela de relógio; o agente pergunta ao servidor, então não há porta para atacar. Pacotes de
  atualização têm uma terceira chave, que fica fora do servidor (ADR 0012).
- **Troca de IP no modelo "confirme ou volta"** — o agente só marca a troca como feita quando fala com o servidor pelo
  IP novo; sem isso dentro do prazo, volta sozinho à configuração anterior (ADR 0013).
- **Auditoria somente-inclusão com hash encadeado** — gatilhos impedem UPDATE/DELETE, cada linha carrega o hash da
  anterior e uma âncora diária fica fora do banco; alterar o passado quebra a cadeia (ADR 0004 e 0009).
- **Permissão obrigatória em toda rota** — uma matriz única (`helpdesk/seguranca/permissoes.py`) e o app não sobe se
  alguma rota não tiver `@exige` ou `@publica`; um teste percorre rota × papel (ADR 0002).
- **SQLite com migrações numeradas e backup antes de cada uma** — um único servidor e poucas dezenas de usuários; o
  migrador aplica `helpdesk/db/migracoes/NNNN_*.sql|py` ao subir (ADR 0005).

## Stack

- Python 3.13, Flask, Waitress
- SQLite com migrações numeradas
- Bootstrap 5 (arquivos locais, sem CDN)
- `cryptography` (Ed25519), `segno` (QR Code)
- Agente: Python empacotado com PyInstaller, serviço do Windows via WinSW
- pytest, pytest-cov, ruff, GitHub Actions

## Como rodar

Precisa de Python 3.13 ou mais novo. Não depende de ERP nem de banco externo: o SQLite é criado e migrado na primeira
subida.

```
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env            # Linux/macOS: cp .env.example .env  (troque SECRET_KEY)
python usuarios.py criar admin "Administrador" --admin
python app.py
```

- Portal do colaborador: `http://localhost:8000/` (porta padrão da variável `PORTA`).
- Área do TI: `http://localhost:8000/login`. No primeiro login o administrador cadastra um app autenticador (TOTP),
  obrigatório para esse perfil.
- Com `EMAIL_MODO=log` (o valor do `.env.example`) nenhum e-mail sai: destinatário e assunto vão para o console e o
  código de acesso do portal também aparece ali, para entrar sem servidor de e-mail.
- WhatsApp (`WPP_MODO`) e leitura da caixa de e-mail (`EMAIL_ENTRADA_MODO`) começam desligados e têm modo `log`. O
  WhatsApp depende de um gateway separado, fora deste repositório.
- O agente (`AGENTE_MODO`) começa desligado; `simulacao` faz o agente conferir e registrar cada ação sem executá-la.
  Instalar o agente exige Windows e o pacote gerado por `agente/build.ps1` (ver `docs/agente.md`).
- Dados fictícios para as telas: `python scripts/dados_ficticios.py demo.db` e depois `HELPDESK_DB=demo.db` no `.env`.

## Testes

```
pip install -r requirements-dev.txt
python -m pytest
python -m ruff check .
```

Rodam sem acesso externo (no máximo um servidor em 127.0.0.1), com banco temporário e e-mail/WhatsApp em modo log. Cobrem permissões (rota × papel), portal e
código de acesso, fila e SLA em horário comercial, auditoria encadeada, migrações, LGPD, notificações, relatórios e o
agente de verdade falando com o servidor pelo `test_client`, com um executor falso (comandos adulterados, repetidos,
vencidos ou fora do catálogo, troca de IP com reversão). O CI (`.github/workflows/testes.yml`) roda lint, testes e
barra a mudança se a cobertura de `helpdesk/servicos/` cair abaixo de 80%.

## Estrutura

```
app.py                 entrada do serviço (Waitress)
usuarios.py            contas do TI pela linha de comando
configuracao.py        leitura do .env / empresa.env
helpdesk/
  web/                 blueprints: publico, colaborador, ti, admin, api do agente
  servicos/            regras de negócio (sem Flask)
  db/                  migrações, migrador e repositórios (SQL parametrizado)
  seguranca/           permissões, sessão, CSRF, TOTP, Ed25519, cabeçalhos
  templates/, static/  telas (Jinja + Bootstrap)
agente/
  agente_ti/           código do agente Windows
  scripts/             gerar chave de publicação e assinar versões
tests/                 pytest (servidor e agente)
scripts/               dados fictícios para teste e demonstração
docs/                  arquitetura, segurança, agente, etiquetas, API (OpenAPI) e ADRs
```

---

Código publicado para avaliação técnica. Sem licença de uso. Portfólio: https://matheusggl.pages.dev
