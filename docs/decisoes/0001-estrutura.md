# ADR 0001 — Código em camadas no pacote `helpdesk/`

- **Data:** 09/11/2026 · **Situação:** aceita · **Fase:** 01 (fundação)

## Contexto

A V1 tinha tudo em um `app.py` de ~1100 linhas: rotas, regras, SQL, e-mails e segurança juntos, com estado global
criado na importação (configuração lida, chave gerada, conexão com caminho fixo). As fases 02–08 vão acrescentar
portal do colaborador, console do TI, agente das máquinas e ações remotas. Sem separar responsabilidades, cada fase
aumentaria o risco de quebrar as outras, e a regra de negócio só era testável via HTTP.

## Decisão

Pacote `helpdesk/` com app factory e três camadas, sem mudar o que o usuário vê nem as URLs:

```
app.py                 só cria o app e serve com Waitress (o painel do servidor roda `python app.py`)
usuarios.py            linha de comando + contrato JSON do botão Usuários do painel (inalterado)
helpdesk/
  __init__.py          create_app(config) — nada acontece na importação
  config.py            única leitura do ambiente (via configuracao.py); valida modos e números
  db/                  Banco (conexões), migrador + migracoes/NNNN_*.sql|py, repositorios/ (só SQL)
  servicos/            regras sem Flask: chamados, equipamentos, contas, auditoria, notificacoes, anexos
  seguranca/           permissoes (matriz), sessao, csrf, cabecalhos, limitador
  web/                 blueprints finos: publico, colaborador, ti, admin, api (+ filtros e erros)
  templates/ static/
```

Regras de dependência: `web → servicos → db`. Serviços não importam Flask; recebem a conexão (a transação é do
chamador) e, nas escritas, o `Ator` (quem, papel, IP) para a auditoria. **Toda escrita passa por um serviço**;
leituras simples podem ir da rota direto ao repositório (evita funções de serviço que só repassam).
Mensagens de e-mail são montadas pelos serviços e enviadas pela rota **depois do commit**.

## Consequências

- Regra de negócio testável sem HTTP (`tests/test_servicos.py`); testes de comportamento usam a fixture `hd`
  (`tests/apoio.py`), então reorganizar o código não exige reescrever os testes.
- Endpoints mudaram de nome (`admin` → `ti.chamados`, `equipe` → `admin.equipe`...), mas as **URLs são as mesmas**
  (`/e/<código>` está impresso nas etiquetas).
- `banco.py`, `contas.py`, `emails.py` e `equipamentos.py` da raiz deixaram de existir (estão em `helpdesk/`).
- `configuracao.py` continua na raiz (arquivo comum a todos os sistemas internos).
- Qualidade: pytest (os 42 testes da V1 convertidos sem mudar asserções), ruff, CI no GitHub Actions (Windows,
  Python 3.13 do servidor) e cobertura mínima de 80% em `helpdesk/servicos`.
