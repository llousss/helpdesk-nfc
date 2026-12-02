# ADR 0010 — Configurações versionadas e LGPD

- **Data:** 10/11/2026 · **Situação:** aceita · **Fase:** 04

## Contexto

A fase 04 pede configurações em telas (não no `.env`), cada alteração auditada e **reversível**, e o básico da
LGPD: retenção, exportação e anonimização dos dados de uma pessoa, com o motivo registrado.

## Decisão

### Configurações
- Migração 0011: tabela `config_versoes (secao, valor JSON da seção INTEIRA depois da mudança, quando, por, acao,
  restaurada_de)`. Toda gravação (serviço `servicos/configuracoes.py`) faz, na mesma transação, a mudança, a
  auditoria e a versão. Na primeira mudança de uma seção, antes guarda a versão "original" (`config.original`), para
  dar para voltar ao padrão.
- Restaurar = gravar a versão antiga como **nova** versão (`config.restaurar`, com `restaurada_de`); nada é apagado.
  O formato da versão é conferido antes de pôr em uso.
- Seções de tabela própria (`feriados`, `sla_politicas`) entram como **foto da tabela**; restaurar troca a tabela.
- Seções: sla, expediente, feriados, conclusao, causas, categorias, textos_email, dominios, etiquetas, seguranca,
  retencao. As três últimas (e a restauração delas) pedem **reautenticação**.
- Valores que vivem em memória (categorias, textos dos e-mails, domínios aceitos, endereço das etiquetas) são postos
  em uso por `configuracoes.aplicar` a cada gravação e conferidos por um `before_app_request` no máximo a cada 10 s
  (`MAX(id)` de `config_versoes`): outra instância no mesmo banco ou a linha de comando também valem. A Config do
  `.env` fica guardada (`config_env`) para "voltar ao do .env".
- Categorias: as de fábrica nunca somem (chamados antigos usam a chave), só desativam; "Outro" fica sempre ativa;
  novas ganham chave a partir do nome. Ícones de uma lista fixa do Bootstrap Icons local.
- Textos dos e-mails: só assunto e abertura dos e-mails ao colaborador; marcadores `{id} {nome} {primeiro_nome}
  {titulo}` com formatação própria (sem `str.format`, sem acesso a atributos), assunto numa linha só. O que é igual
  ao padrão não é guardado.
- Domínios: a tela não aceita lista vazia (vazio no `.env` significa "sem restrição"; pela tela isso não é possível).
- Endereço das etiquetas: só esquema + servidor (sem caminho/consulta), confirmação digitada "QUEBRAR ETIQUETAS".
- Respostas prontas (macros) continuam na tela delas: já eram auditadas (`macro.*`); não entram no histórico.

### LGPD (`servicos/privacidade.py`, tela Privacidade)
- **Exportar** (motivo obrigatório, `lgpd.exportar` com o e-mail e a contagem): conta do portal, chamados que a
  pessoa abriu com a conversa pública (sem notas internas), +1, lista de anexos (sem o conteúdo), pedidos de código
  (data/IP) e as linhas da auditoria feitas por ela. JSON baixado; e-mail sempre no corpo do POST, nunca na URL.
- **Anonimizar a pedido** (motivo + digitar "ANONIMIZAR"): nome/e-mail viram "Anonimizado"/vazio nos chamados, +1 e
  mensagens dela; apaga a conta do portal, pedidos de código e leituras; votos em artigos ficam com um marcador.
  A auditoria (`lgpd.anonimizar`) guarda o motivo e só um resumo SHA-256 do e-mail (dá para conferir um pedido sem
  guardar o endereço).
- **Retenção**: `retencao.meses` (0 = desligado, **padrão desligado**, mínimo 6). Tarefa diária (`tarefas.py`,
  trava `lgpd_retencao`) anonimiza chamados **Concluídos** (pela data de fechamento/conclusão) ou excluídos há mais
  de N meses, em lotes de 500; auditada como `lgpd.retencao` pelo usuário `sistema`. Contas do portal não são
  apagadas pela retenção (a pessoa pode continuar usando).
- Nunca apaga chamado: números, SLA e histórico do equipamento continuam. Coluna `chamados.anonimizado_em`.

## Riscos aceitos / limites

- **Textos livres ficam** (descrição, conversa, solução, comentário da avaliação, `equipamentos.responsavel`): podem
  citar nomes ou telefones. Anonimizá-los destruiria o histórico técnico; quem pedir para ser esquecido e tiver dado
  pessoal no texto é atendido à mão pelo administrador.
- **Auditoria não muda** (somente-inclusão, cadeia de hash): logins e IPs de colaboradores continuam nela como
  registro de segurança (legítimo interesse/obrigação de segurança). A exportação os inclui.
- Backups antigos (app e painel) continuam com os dados até sair da retenção deles.
- Decidir com o responsável pelo TI o prazo de retenção (sugestão: 24 meses) antes de ligar.
