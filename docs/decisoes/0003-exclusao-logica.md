# ADR 0003 — Exclusão lógica de chamados e anexos

- **Data:** 09/11/2026 · **Situação:** aceita · **Fase:** 01

## Contexto

Na V1, excluir apagava a linha do chamado, as pessoas do +1 e os arquivos do disco, sem registro de quem fez.
Para auditoria (e para um "desfazer" futuro), nada que o TI exclui pode sumir de vez.

## Decisão

- Migração 0003: `chamados.excluido_em` / `excluido_por` e tabela `anexos` (um arquivo por linha, com
  `excluido_em` / `excluido_por`). A 0004 copia para `anexos` os nomes que a V1 guardava em
  `imagem_filename` / `video_filename` (separados por `;`).
- Excluir = marcar (serviço `chamados.excluir` / `excluir_anexo`, auditado). **Os arquivos ficam na pasta.**
- Toda consulta dos repositórios filtra `excluido_em IS NULL`; a rota `/uploads/<arquivo>` só serve arquivo
  registrado em `anexos`, não excluído, de chamado não excluído (na V1 servia qualquer arquivo da pasta).
- As colunas antigas continuam sendo preenchidas nos chamados novos.

## Consequências

- Se for preciso **voltar para a V1** pelo painel, ela funciona com o banco migrado, mas volta a mostrar os
  chamados excluídos na V2 (ela não conhece `excluido_em`).
- A pasta `uploads` só cresce: a limpeza definitiva (prazo de retenção, LGPD) entra na fase 04, com tela de
  lixeira/restaurar.
- Ainda não há tela para excluir um anexo isolado (serviço pronto e testado; tela nas fases 03/04).
