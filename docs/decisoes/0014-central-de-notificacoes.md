# ADR 0014 — Central de notificações: fila no SQLite, agrupamento por chamado, canais por adaptador

- **Data:** 12/11/2026 · **Situação:** aceita (pronta, aguardando publicação) · **Fase:** 07

## Contexto

Até a fase 06 cada tela mandava o e-mail direto (uma thread por envio, sem retentativa): uma queda do Gmail perdia o
aviso, e "assumir, responder e concluir" em sequência gerava três e-mails. A fase 07 pede WhatsApp e sino, preferências
por pessoa, horário de silêncio, agrupamento, deduplicação e retentativa, sempre com o teste sem disparar nada.

## Decisão

1. **Uma porta de entrada**: as regras continuam devolvendo as mensagens e as rotas continuam chamando
   `correio.enviar(msgs)` depois do commit. A mensagem passou a ser uma `Mensagem` (tupla com `evento`, `chamado`,
   `urgente`, `resumo`), então nenhuma rota mudou e o código antigo que lê `m[0]`, `m[1]` continua valendo.
2. **Fila persistente no próprio SQLite** (`notificacoes`), uma linha por mensagem que vai sair, com as partes em JSON.
   Nada de Redis/Celery: um serviço, < 50 pessoas, o banco já tem backup e cópia na troca do painel.
3. **Agrupamento na entrada**: novidade do mesmo canal + destino + chamado entra na linha que ainda está na fila e
   adia a saída (3 min depois da última, no máximo 10 min depois da primeira). A confirmação de abertura e o aviso de
   chamado novo saem na hora; urgentes não agrupam nem respeitam silêncio.
4. **Deduplicação por hash** (canal, destino, evento, chamado, assunto, corpo) por 10 min, em tabela própria.
5. **Envio por uma thread** a cada 5 s (acordada quando chega mensagem), com reserva atômica (`UPDATE ... WHERE
   estado = 'pendente'`), retentativa 1/5/15/60/180 min e "desistida" visível na tela Sistema. "Enviando" parado há 10
   min volta para a fila (processo caiu no meio).
6. **Canais por adaptador** (`servicos/canais.py`): e-mail (SMTP/log, texto + HTML), WhatsApp (wpp-gateway/log).
   O sino é gravado na hora, na mesma transação da fila.
7. **Preferências em JSON** (`notif_prefs` em `colaboradores` e `usuarios`), com padrão no código; JSON inválido =
   padrão. As chaves gerais antigas (`notif_email`, `notif_wpp`) continuam mandando no canal inteiro.
8. **Teste nunca dispara**: `EMAIL_MODO=log` e `WPP_MODO=log` só registram; `WPP_MODO=enviar` é tratado como `log`
   quando o e-mail não está em `smtp`.
9. **E-mail de entrada pronto e desligado**: o token do assunto só aparece com a leitura ligada; validação do
   remetente pelo `Authentication-Results` do próprio provedor (DMARC/DKIM) e pelo HMAC do token.
10. **XLSX sem dependência**: o app escreve o zip/XML mínimo (uma aba, texto e número), em vez de levar `openpyxl`
    para o servidor.

## Consequências

- Um aviso agora leva até alguns segundos (ou os minutos do agrupamento) para sair; o código de acesso continua na
  hora (urgente).
- Os e-mails agrupados trocam três assuntos por um (`... (+2 novidades)`), com cada novidade em ordem no corpo.
- A fila cresce no `helpdesk.db`; a limpeza diária apaga o que saiu há mais de 30 dias.
- Alertas de SLA "em risco" de prioridade não crítica deixaram de ir por e-mail (só sino e resumo diário).
- O WhatsApp depende de uma rota nova no `wpp-gateway` e de um template aprovado na Meta (docs/notificacoes.md).
