# ADR 0004 — Auditoria somente-inclusão encadeada por hash

- **Data:** 09/11/2026 · **Situação:** aceita · **Fase:** 01 (tela de consulta: fase 04)

## Decisão

- Tabela `auditoria` (migração 0002): quando (UTC), usuário, papel, IP, ação, alvo (tipo + id), antes/depois em
  JSON resumido, `hash_anterior` e `hash`.
- Gatilhos `BEFORE UPDATE` / `BEFORE DELETE` abortam qualquer alteração pelo SQLite.
- `hash = SHA-256(JSON canônico de [id, quando, usuario, papel, ip, acao, alvo_tipo, alvo_id, antes, depois,
  hash_anterior])`; a primeira linha encadeia em 64 zeros.
- Uma função só grava: `servicos.auditoria.auditar(conn, ator, acao, ...)`, chamada **pelos serviços**, na mesma
  transação da mudança (falhou a mudança, some a linha; falhou a auditoria, a mudança não vale). Antes de ler o
  último hash ela pega a trava de escrita (`BEGIN IMMEDIATE`), para duas gravações simultâneas não encadearem no
  mesmo registro.
- Resumo: textos cortados em 200 caracteres, listas em 50 itens, e qualquer campo com `senha`, `hash`, `token`,
  `secret` ou `chave` no nome vira `***`.
- Verificador: `python -m helpdesk verificar` (ou `servicos.auditoria.verificar_cadeia`) aponta linha alterada,
  linha apagada no meio (buraco no id ou hash que não encadeia) e linhas apagadas do fim (`sqlite_sequence`).

### O que é auditado hoje

`login.ok`, `login.falha` (inclusive no primeiro acesso), `equipe.primeiro_admin`, `equipe.criar`,
`equipe.alterar`, `equipe.senha`, `equipe.remover`, `equipamento.criar|editar|ativar|desativar|importar`,
`chamado.status`, `chamado.excluir`, `anexo.excluir`. Mudanças pelo painel do servidor / linha de comando entram
como usuário `painel`. Abrir chamado e dar +1 não são auditados (o próprio chamado é o registro).

## Limites conhecidos

- Quem tem acesso ao arquivo do banco pode remover os gatilhos e **recalcular a cadeia inteira**. Para pegar isso é
  preciso uma âncora fora do servidor (ex.: hash da última linha enviado por e-mail/log diário) — fase 04.
- Login com falha registra o texto digitado como usuário (até 60 caracteres), útil para ver tentativas, mas pode
  conter uma senha digitada no campo errado. Na fase 04, com a tela de auditoria, avaliar mascarar.
- Sem tela ainda: consulta pelo comando acima ou direto no SQLite.
