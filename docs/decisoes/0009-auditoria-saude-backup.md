# ADR 0009 — Tela da auditoria, âncora externa, saúde do sistema e backup do app

- **Data:** 10/11/2026 · **Situação:** aceita · **Fase:** 04

## Decisões

- **Tela da auditoria** (`/admin/auditoria`, só administrador **com reautenticação**): filtros por pessoa (prefixo do
  login), ação (prefixo, ex. `login.`), alvo (tipo + id), período (dias no horário de Brasília) e "a partir do nº";
  50 por página, mais recentes primeiro; detalhe campo a campo do antes/depois. A cadeia é **recalculada a cada
  abertura** e a tela diz "Íntegra" ou "Alterada a partir do registro X" (`Verificacao.primeiro_id`; os textos de
  `problemas` não mudaram). **CSV** com os mesmos filtros (`;`, UTF-8 com BOM, até 50 mil linhas), células que
  começam com `= + - @` viram texto (injeção de fórmula no Excel), e a exportação é auditada (`auditoria.exportar`).
- **Âncora externa** (pendência do ADR 0004): junto com o backup diário, `id` + `hash` da última linha vão para
  `auditoria-ancoras-pPORTA.jsonl` na pasta de backups e para o log. `verificar_cadeia(conn, ancoras)` acusa a
  âncora cujo hash não bate (cadeia recalculada) ou cuja linha sumiu.
- **Saúde do sistema** (`/admin/saude`, administrador, sem reautenticação: não mostra dado pessoal): tamanho do
  banco/uploads, backups, **erros recentes** (handler de logging em memória, últimas 50 linhas WARNING/ERROR, com
  `senha=`/`token:`... mascarados e sem traceback), tarefas em segundo plano (marca "parada?" depois de 2 dias),
  versão publicada lida de `HELPDESK_VERSAO` ou do `.git` (sem subprocesso), esquema, modos e sessões abertas.
- **Backup do app**: diário a partir de 01:30 (antes do zip do painel, 02:00), cópia pela API de backup do SQLite +
  `quick_check`, espelho incremental dos uploads (nunca apaga), retenção `BACKUP_DIAS` (14), pasta
  `HELPDESK_BACKUPS`. A trava em `tarefas_execucao` é marcada antes de copiar: falha não repete a cada minuto
  (aparece nos erros recentes; o administrador tem "Fazer backup agora"). Cópias, espelho e âncoras levam a
  **porta** no nome: a instância de teste copia o `.env` da produção e pode cair na mesma pasta.
- Linha de comando: `python -m helpdesk backup` e `conferir-backup ARQUIVO` (teste de restauração só leitura).

## Consequências

- Abrir a auditoria custa uma passada pela tabela inteira (ok para centenas de milhares de linhas no SQLite).
- Restaurar um banco antigo faz as âncoras posteriores acusarem: a restauração precisa registrar uma âncora nova.
- Âncora no mesmo servidor não resiste a quem é administrador da máquina; fica registrado como risco aceito até
  existir destino de backup fora do servidor.
