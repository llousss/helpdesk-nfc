# ADR 0005 — Migrações numeradas com backup verificado

- **Data:** 09/11/2026 · **Situação:** aceita · **Fase:** 01

## Contexto

A V1 tinha uma função `migrar()` que comparava o esquema esperado com o real e criava o que faltava, controlada por
`PRAGMA user_version` (0, 1 ou 2). Isso não escala para oito fases: não registra o que rodou nem permite migração
de dados.

## Decisão

- Arquivos `helpdesk/db/migracoes/NNNN_nome.sql` ou `.py` (com `aplicar(conn)`), aplicados em ordem, **uma vez**,
  cada um na sua transação, e registrados na tabela `migracoes` (número, nome, quando). `user_version` acompanha o
  maior número aplicado.
- `.py` só quando SQL puro não é idempotente/seguro: a **0001** adota bancos de qualquer idade (só `chamados`, como
  o HelpDesk-legado; V1 das etiquetas; V1 completa) criando apenas o que falta; a 0004 copia dados para `anexos`.
- Antes de mexer num banco com dados: backup pela API do SQLite em `backups/<banco>-antes-migracao-vNNNN-<data>.db`
  e `PRAGMA quick_check` no backup — backup ruim cancela a migração.
- Nunca altera nem apaga dado antigo; só acrescenta tabela, coluna, índice ou linha.
- Concorrência: `BEGIN IMMEDIATE` e nova checagem de "já aplicada" dentro da transação (duas instâncias no mesmo
  banco não aplicam duas vezes).

## Consequências

- Migração que falha desfaz só ela, deixa o banco como estava antes dela e derruba a subida (o painel mostra o log).
- WAL continua desligado: o `copiar_na_troca` do painel copia só o `.db`. Ligar WAL exige antes ajustar a cópia
  (checkpoint ou API de backup) — anotado para quando houver necessidade de desempenho.
- `python -m helpdesk migrar` aplica sem subir o app; `python -m helpdesk verificar` roda `integrity_check`,
  `foreign_key_check` e a verificação da auditoria.
- Testado em: banco novo, V1 com 300–400 chamados fictícios (`scripts/dados_ficticios.py`), esquema do HelpDesk-legado e
  cópia real do `helpdesk-legado.db` (375 chamados). O HelpDesk ainda não foi usado em produção, então não há banco
  real com chamados.
