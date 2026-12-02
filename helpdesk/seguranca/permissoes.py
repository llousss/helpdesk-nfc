"""Matriz de permissões: o ÚNICO lugar que diz quem pode o quê.

Regras (00-contexto-comum.md, seção 3):
- negar por padrão: ação que não está no conjunto do papel é negada; ação desconhecida é erro de programação;
- checado no servidor (`@exige` nas rotas, `pode` nos serviços quando precisar); os templates usam `pode` só para
  esconder o que a pessoa não pode usar;
- toda rota declara a permissão (`@exige('acao')` ou `@publica`); um teste percorre o mapa de rotas e falha se
  alguma rota nova não declarar.

Papéis: anonimo (sem login, rede local: abre chamado pelo formulário/etiqueta e dá +1), colaborador (login por código
no e-mail, fase 02), gestor (relatórios do próprio setor, fase 08), tecnico e admin (conta do TI).
Decisões do responsável pelo TI em 09/11/2026: 4 papéis + anônimo, com Gestor desde já; excluir chamado/anexo só administrador.
"""
from functools import wraps

from flask import abort, redirect, request, url_for

ANONIMO, COLABORADOR, GESTOR, TECNICO, ADMIN = 'anonimo', 'colaborador', 'gestor', 'tecnico', 'admin'
PAPEIS = (ANONIMO, COLABORADOR, GESTOR, TECNICO, ADMIN)
NOMES_PAPEL = {ANONIMO: 'Sem login', COLABORADOR: 'Colaborador', GESTOR: 'Gestor', TECNICO: 'Técnico',
               ADMIN: 'Administrador'}

# ---- capacidades, agrupadas como na tabela do contexto comum
_ABRIR = {
    'chamado.abrir',            # formulário, etiqueta QR/NFC (e, na fase 07, e-mail)
    'chamado.apoiar',           # "+1: também estou com esse problema"
    'conhecimento.ver',         # base de conhecimento pública e avisos de incidente (fase 02)
}
_PROPRIOS = {
    'chamado.proprio.ver',      # meus chamados (fase 02)
    'chamado.proprio.conversar',
    'chamado.proprio.anexar',
    'chamado.proprio.avaliar',
    'relatorio.proprio',        # relatórios: parcial (os próprios)
}
_CONTA = {'conta.propria'}      # trocar a própria senha
_ATENDER = {
    'chamado.ver',              # fila de chamados do TI
    'chamado.assumir',
    'chamado.atribuir',
    'chamado.status',
    'chamado.prioridade',
    'chamado.responder',        # resposta ao colaborador na conversa (fase 02)
    'chamado.nota_interna',
    'chamado.mesclar',
    'chamado.dividir',          # separar parte do pedido num chamado novo (fase 03)
    'chamado.categoria',
    'chamado.seguir',           # seguidores: recebem as novidades do chamado no painel
    'chamado.tempo',            # registro de tempo gasto (relatórios)
    'macro.usar',               # respostas prontas
    'macro.editar',             # as próprias respostas prontas (as da equipe: config.gerenciar)
    'filtro.salvar',            # filtros salvos da fila, por pessoa
    'anexo.ver',
}
_INVENTARIO = {'equipamento.ver', 'equipamento.editar', 'equipamento.importar', 'equipamento.exportar',
               'etiqueta.imprimir',
               'suprimento.ver', 'suprimento.gerenciar',  # toner etc.: estoque, consumo por impressora (fase 03)
               'manutencao.registrar'}  # manutenção preventiva (fase 03)
_AGENTE = {'agente.ver',          # dispositivos, aba Máquina da ficha (fase 05)
           'agente.vincular',     # ligar/desligar dispositivo ↔ equipamento (fase 05)
           'remoto.baixo_risco',  # ações remotas de baixo risco: spooler, DNS, DHCP, mensagem... (fase 06)
           'remoto.medio_risco'}  # pacote de diagnóstico (fase 06)
_CONTEUDO = {'conhecimento.editar', 'aviso.publicar'}  # base de conhecimento e avisos no portal (fase 02)
_RELATORIO_TI = {'relatorio.operacional'}
_SO_ADMIN = {
    'remoto.alto_risco',        # com reautenticação (fase 04/06)
    'chamado.excluir',          # exclusão lógica + auditoria
    'anexo.excluir',
    'chamado.historico.editar',
    'equipe.gerenciar',
    'config.gerenciar',         # SLA, horário comercial, feriados, regras de automação, causas, respostas da equipe
    'auditoria.ver',            # tela da auditoria (com reautenticação), verificação da cadeia, CSV (fase 04)
    'sistema.saude',            # saúde do sistema: banco, uploads, backups, erros, tarefas, versão (fase 04)
    'lgpd.gerenciar',           # retenção, exportar/anonimizar os dados de uma pessoa (com reautenticação, fase 04)
    'relatorio.todos',
    'agente.gerenciar',         # códigos de registro, revogar dispositivo, versões do agente, coleta (fase 05)
}
_RELATORIO_SETOR = {'relatorio.setor'}

MATRIZ = {
    ANONIMO: frozenset(_ABRIR),
    COLABORADOR: frozenset(_ABRIR | _PROPRIOS),
    GESTOR: frozenset(_ABRIR | _PROPRIOS | _CONTA | _RELATORIO_SETOR),
    TECNICO: frozenset(_ABRIR | _PROPRIOS | _CONTA | _ATENDER | _INVENTARIO | _AGENTE | _RELATORIO_TI | _CONTEUDO),
    ADMIN: frozenset(_ABRIR | _PROPRIOS | _CONTA | _ATENDER | _INVENTARIO | _AGENTE | _RELATORIO_TI | _CONTEUDO
                     | _SO_ADMIN | _RELATORIO_SETOR),
}
ACOES = frozenset().union(*MATRIZ.values())

# Ações que dependem do recurso: além do papel, a regra precisa aceitar (usuario, recurso).
# Sem recurso, a checagem é só pelo papel (ex.: mostrar o menu); com recurso, a regra decide.


def _dono(usuario, recurso):
    email = (usuario or {}).get('email')
    return bool(email) and (recurso or {}).get('email', '').strip().lower() == email.strip().lower()


def _dono_ou_apoiador(usuario, recurso):
    """Quem abriu ou quem deu +1 (o +1 vê só o resumo: o serviço do portal corta o resto)."""
    if _dono(usuario, recurso):
        return True
    email = ((usuario or {}).get('email') or '').strip().lower()
    return bool(email) and any((p.get('email') or '').strip().lower() == email
                               for p in (recurso or {}).get('mais_um', []))


def _mesmo_setor(usuario, recurso):
    if (usuario or {}).get('papel') == ADMIN:
        return True
    setor = (usuario or {}).get('setor')
    return bool(setor) and (recurso or {}).get('setor') == setor


REGRAS_RECURSO = {
    'chamado.proprio.ver': _dono_ou_apoiador,
    'chamado.proprio.conversar': _dono,
    'chamado.proprio.anexar': _dono,
    'chamado.proprio.avaliar': _dono,
    'relatorio.setor': _mesmo_setor,
}


def papel_de(usuario):
    """Papel efetivo: usuário ausente, inativo ou com perfil fora da matriz conta como anônimo."""
    if not usuario or not usuario.get('ativo', False):
        return ANONIMO
    papel = usuario.get('papel') or usuario.get('perfil')
    return papel if papel in MATRIZ else ANONIMO


def pode(usuario, acao, recurso=None):
    if acao not in ACOES:
        raise ValueError(f'Ação de permissão desconhecida: {acao!r} (declare em seguranca/permissoes.py)')
    if acao not in MATRIZ[papel_de(usuario)]:
        return False
    regra = REGRAS_RECURSO.get(acao)
    return True if regra is None or recurso is None else regra(usuario, recurso)


# ---------------------------------------------------------------- uso nas rotas

# Ações do portal: sem login, a pessoa vai para a entrada por código (e-mail), não para o login do TI.
ACOES_PORTAL = frozenset({'chamado.proprio.ver', 'chamado.proprio.conversar', 'chamado.proprio.anexar',
                          'chamado.proprio.avaliar', 'relatorio.proprio'})

def exige(acao):
    """Rota só para quem `pode(usuario, acao)`. Sem login: vai para o login (e volta). Logado sem permissão: 403."""
    if acao not in ACOES:
        raise ValueError(f'Ação de permissão desconhecida: {acao!r}')

    def decorar(view):
        @wraps(view)
        def interno(*a, **kw):
            from .sessao import pendente_totp, usuario_atual
            u = usuario_atual()
            if not pode(u, acao):
                # anônimo, ou colaborador do portal numa rota do TI (pode ser um técnico que ainda não entrou no TI)
                if papel_de(u) == ANONIMO or (papel_de(u) == COLABORADOR and acao not in ACOES_PORTAL):
                    # POST não pode ser repetido como GET depois do login: volta para a lista
                    proximo = request.full_path.rstrip('?') if request.method == 'GET' else None
                    destino = 'colaborador.entrar' if acao in ACOES_PORTAL else 'publico.login'
                    if destino == 'publico.login' and pendente_totp():  # senha certa, falta o app autenticador
                        destino = 'ti.app_autenticador'
                    return redirect(url_for(destino, proximo=proximo))
                abort(403)
            return view(*a, **kw)
        interno.permissao = acao
        return interno
    return decorar


def publica(view):
    """Rota aberta a todos (página inicial, login, sucesso...). Declarar é obrigatório: ver o teste da matriz."""
    view.permissao = None
    return view


def rotas_sem_permissao(app):
    """Endpoints que não declararam permissão (nem @exige nem @publica). Tem de ser lista vazia."""
    return sorted(endpoint for endpoint, view in app.view_functions.items()
                  if endpoint != 'static' and not hasattr(view, 'permissao'))
