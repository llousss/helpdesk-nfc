# Decisões de arquitetura (ADRs)

Um arquivo curto por decisão relevante: contexto, decisão, consequências e, quando houve, alternativas descartadas.
Decisão nova = arquivo novo com o próximo número; decisão revista = atualizar a situação da antiga e apontar a nova.

| Nº | Decisão | Fase | Situação |
|---|---|---|---|
| [0001](0001-estrutura.md) | Código em camadas no pacote `helpdesk/` (app factory, blueprints, serviços, repositórios) | 01 | aceita |
| [0002](0002-permissoes.md) | Matriz de permissões única, negar por padrão | 01 | aceita |
| [0003](0003-exclusao-logica.md) | Exclusão lógica de chamados e anexos | 01 | aceita |
| [0004](0004-auditoria.md) | Auditoria somente-inclusão encadeada por hash | 01 (tela: 04) | aceita |
| [0005](0005-migracoes.md) | Migrações numeradas com backup verificado | 01 | aceita |
| [0006](0006-https-interno.md) | HTTPS interno (código na fase 04, implantado em 11/11/2026 com Caddy) | 01 → 04 | aceita, no ar |
| [0007](0007-portal-colaborador.md) | Portal do colaborador: identidade por e-mail, sem PWA offline | 02 | aceita |
| [0008](0008-console-ti.md) | Console do TI: SLA em horário comercial, automação simples, SSE curto, mesclar sem mover dados | 03 | aceita |
| [0009](0009-auditoria-saude-backup.md) | Tela da auditoria, âncora externa, saúde do sistema e backup do app | 04 | aceita |
| [0010](0010-configuracoes-versionadas-lgpd.md) | Configurações versionadas e LGPD | 04 | aceita |
| [0011](0011-autenticacao-da-ti.md) | Autenticação do TI: app autenticador, sessões no servidor, reautenticação, bloqueio | 04 | aceita |
| [0012](0012-agente-das-maquinas.md) | Agente das máquinas: registro, assinaturas e atualização | 05 | aceita |
| [0013](0013-acoes-remotas.md) | Ações remotas: catálogo fechado, comando assinado, "confirme ou volta" na rede | 06 | aceita (11/11/2026) |
| [0014](0014-central-de-notificacoes.md) | Central de notificações: fila no SQLite, agrupamento, canais por adaptador | 07 | aceita (12/11/2026), não publicada |
| [0015](0015-relatorios.md) | Relatórios: minutos úteis com mediana/p90, operacional × admin, sem biblioteca | 08 | proposta |

As ADRs 0007 e 0008 não têm a linha "Situação" no cabeçalho (formato da época); foram aceitas em
09/11/2026 e estão em produção.
