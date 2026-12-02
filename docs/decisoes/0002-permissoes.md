# ADR 0002 — Matriz de permissões única, negar por padrão

- **Data:** 09/11/2026 · **Situação:** aceita · **Fase:** 01

## Contexto

A V1 tinha dois decorators (`precisa_login`, `precisa_admin`) e checagens soltas nos templates
(`usuario.admin`, `logado`). A V2 terá cinco tipos de acesso e ações sensíveis (ações remotas nas máquinas).

## Decisão

`helpdesk/seguranca/permissoes.py` é o único lugar que diz quem pode o quê:

- `MATRIZ`: papel → conjunto de ações, espelhando a tabela da seção 3 do `00-contexto-comum.md`.
- `pode(usuario, acao, recurso=None)`: ação fora do conjunto do papel é negada; **ação desconhecida é erro**
  (protege contra erro de digitação que liberaria ou bloquearia algo sem ninguém perceber). Regras por recurso
  (`chamado.proprio.*` = dono do chamado; `relatorio.setor` = mesmo setor) ficam em `REGRAS_RECURSO`.
- `@exige('acao')` nas rotas (sem login → tela de login; logado sem permissão → 403) e `@publica` nas páginas
  abertas. **O app não sobe** se alguma rota não declarar nenhum dos dois, e um teste percorre todas as rotas ×
  todos os papéis.
- Templates usam `pode('acao')` só para esconder o que a pessoa não pode usar; a checagem que vale é a do servidor.

### Decisões do responsável pelo TI (09/11/2026)

| Pergunta | Decisão |
|---|---|
| Papéis | Colaborador, Técnico, **Gestor** (relatórios do próprio setor) e Administrador, mais o acesso sem login (rede local) |
| Quem exclui chamado/anexo | **Só administrador** (exclusão lógica + auditoria). O técnico deixa de ver o botão Excluir |
| HTTPS interno | Fase 04 (ver ADR 0006) |

## Consequências

- Gestor e colaborador já existem na matriz e nos testes, mas **ainda não há cadastro deles**: `servicos/contas.py`
  só cria técnico e administrador. O colaborador entra na fase 02 (login por código no e-mail) e o gestor junto
  com os relatórios (fase 08), quando houver tela para ele.
- Ações remotas de alto risco exigirão reautenticação (fase 04/06), além da permissão.
- Mudança visível desta fase: técnico não vê mais a coluna Excluir; o texto de confirmação passou a dizer que o
  chamado sai da lista e fica no histórico.
