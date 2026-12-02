# 0008 — Console do TI: SLA em horário comercial, automação simples, SSE curto, mesclar sem mover dados

Data: 09/11/2026 · Fase 03

## Decisões

1. **SLA calculado, não gravado.** Prazos de 1ª resposta e de resolução em minutos úteis (`servicos/sla.py`, cálculo
   puro). Horário comercial e feriados nas Configurações; fuso fixo de Brasília (sem horário de verão desde 2019, e o
   Windows não tem a base `zoneinfo` sem o pacote `tzdata`). Pausa (`sla_pausas`) enquanto “Aguardando colaborador” e
   enquanto resolvido; reabrir continua de onde parou. “Em risco” = falta ¼ do prazo ou menos (mínimo 15 min).
2. **Prioridade** Baixa/Normal/Alta/Crítica; começa Normal, regras só sobem; ajuste manual trava (`prioridade_manual`).
3. **Automação**: condições e ações fixas em JSON (sem linguagem de regra), cada regra age uma vez por chamado
   (`regra_execucoes`), explicação em nota interna “Automação” e no cabeçalho. Condição desconhecida não age.
4. **Atualização ao vivo por SSE** com conexões de até 25 s e `Last-Event-ID` (Waitress não tem thread infinita);
   só a aba visível fica conectada; `threads=32`. A fila de eventos (`eventos_ti`) é alimentada por **gatilhos** do
   SQLite: nenhum caminho de código esquece de avisar. O evento só leva nº e tipo; o conteúdo vem pela sessão normal.
5. **Busca FTS5** (`busca_chamados`, gatilhos, sem acento, prefixo). Sem FTS5 no SQLite do Python, a migração 0008
   não cria nada e a fila usa LIKE.
6. **Mesclar não move dados**: o duplicado é encerrado com `mesclado_em`, quem abriu e o +1 dele viram +1 do
   principal, e a tela do principal mostra a conversa do duplicado. Reversível e sem expor a conversa de uma pessoa
   à outra no portal.
7. **Incidente = aviso da fase 02** com equipamentos afetados (`aviso_equipamentos`), opção “só o TI” e “Resolver
   todos” (conclui os ligados com a mesma mensagem).
8. **Concluir exige solução por padrão** (configurável); causa opcional por padrão. Mudança de comportamento: o
   concluir sem texto da V1 agora pede a solução.
9. **Alertas** em segundo plano (`helpdesk/tarefas.py`, só pelo `app.py`), trava em `tarefas_execucao`, um e-mail
   agrupado por rodada para EMAIL_ADMIN, cada estágio uma vez (`sla_alertas`).
10. Iniciar o atendimento de chamado sem responsável torna quem iniciou o responsável; pegar chamado de outro técnico
    pede confirmação.
