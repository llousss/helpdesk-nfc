"""Sessão: quem está logado (TI por usuário/senha + app autenticador, colaborador por código no e-mail), entrar/sair e
o Ator da auditoria.

As duas identidades convivem no mesmo cookie (um técnico pode também entrar no portal com o próprio e-mail):
- TI (fase 04): o cookie leva só 'sid', um token aleatório; a sessão de verdade fica na tabela `sessoes`
  (servicos/sessoes.py), listável e revogável, com expiração por inatividade (SESSAO_HORAS) e prazo máximo.
  Conta que exige app autenticador (administrador; técnico conforme configuração) e ainda não confirmou o código
  nesta sessão NÃO tem identidade: `usuario_ti()` é None e só o cadastro do app funciona (`pendente_totp()`).
- colaborador: 'colab' + 'colab_versao' + 'colab_ate' (expira em COLAB_SESSAO_DIAS).
As duas conferem o banco a cada requisição: desativar, trocar senha/perfil ou "sair de todos os aparelhos" (versao)
derruba a sessão na hora. `usuario_atual()` é a identidade das permissões: a do TI, se houver; senão a do colaborador.
"""
import secrets
import time

from flask import current_app, g, request, session

from ..servicos import acesso, contas, dois_fatores, sessoes
from ..servicos.auditoria import Ator
from .permissoes import papel_de

CHAVES_TI = ('sid', 'pre_login', 'usuario', 'versao', 'ti_ate')  # usuario/versao/ti_ate: cookies de antes da fase 04
CHAVES_COLAB = ('colab', 'colab_versao', 'colab_ate')
PRE_LOGIN_S = 300  # senha certa -> tempo para digitar o código do app


def ext():
    return current_app.extensions['helpdesk']


def _limpar(chaves):
    for k in chaves:
        session.pop(k, None)


def _carregar_ti():
    g.usuario_ti = g.sessao_ti = g.pendente_totp = None
    token = session.get('sid')
    if not token:
        if any(k in session for k in ('usuario', 'versao', 'ti_ate')):
            _limpar(CHAVES_TI)  # cookie de antes da fase 04: entra de novo
        return
    with ext().banco.conexao() as conn:
        s = sessoes.validar(conn, token, ext().config.sessao_horas)
        u = contas.obter(conn, s['login']) if s else None
        if s and u and u['ativo'] and u['versao'] == s['versao']:
            g.sessao_ti = s
            if not s['mfa_em'] and dois_fatores.exigido(conn, u):
                g.pendente_totp = u
            else:
                g.usuario_ti = u
            return
        if s:  # conta mudou (senha, perfil, desativada, TOTP redefinido): a sessão acaba aqui
            sessoes.encerrar_conta_alterada(conn, s['id'])
    _limpar(CHAVES_TI)


def usuario_ti():
    """Conta do TI logada (dict de contas) ou None. Sessão que ainda deve o app autenticador conta como None."""
    if 'usuario_ti' not in g:
        _carregar_ti()
    return g.usuario_ti


def sessao_servidor():
    """Linha da sessão do TI (dict) desta requisição, inclusive a que ainda deve o TOTP; None sem sessão."""
    usuario_ti()
    return g.sessao_ti


def pendente_totp():
    """Conta logada com senha certa que ainda precisa cadastrar/confirmar o app autenticador nesta sessão."""
    usuario_ti()
    return g.pendente_totp


def colaborador_atual():
    """Colaborador logado pelo código (dict de acesso.publico) ou None."""
    if 'colaborador' not in g:
        g.colaborador = None
        email = session.get('colab')
        if email:
            with ext().banco.conexao() as conn:
                p = acesso.obter(conn, email)
            if (p and p['ativo'] and p['versao'] == session.get('colab_versao')
                    and session.get('colab_ate', 0) > time.time()):
                g.colaborador = p
            else:
                _limpar(CHAVES_COLAB)
    return g.colaborador


def usuario_atual():
    """Identidade usada nas permissões: a conta do TI, se houver; senão o colaborador; senão None (anônimo)."""
    return usuario_ti() or colaborador_atual()


def ip():
    return request.remote_addr or '?'


def ator_atual():
    u = usuario_atual()
    if u:
        return Ator(u['login'], papel_de(u), ip(), u['nome'])
    return Ator(None, 'anonimo', ip())


def ator_colaborador(p):
    return Ator(p['email'], 'colaborador', ip(), p['nome'])


def entrar(u, mfa):
    """Abre a sessão do TI no servidor. Descarta a sessão anterior do TI (evita fixação) e o token de CSRF, e
    mantém a do portal, se houver. `mfa`: o código do app autenticador foi conferido agora. Devolve o id da sessão."""
    anterior = session.get('sid')
    portal = {k: session[k] for k in CHAVES_COLAB if k in session}
    with ext().banco.conexao() as conn:
        sessoes.encerrar_token(conn, anterior, u['login'])
        token, sid = sessoes.abrir(conn, u, ip(), request.headers.get('User-Agent'), mfa)
    session.clear()
    session.update(portal)
    session.permanent = True
    session['sid'] = token
    for k in ('usuario_ti', 'sessao_ti', 'pendente_totp'):
        g.pop(k, None)
    return sid


def confirmar_mfa():
    """O código do app foi conferido nesta sessão (cadastro no primeiro login)."""
    s = sessao_servidor()
    if s:
        with ext().banco.conexao() as conn:
            sessoes.marcar_mfa(conn, s['id'])
        for k in ('usuario_ti', 'sessao_ti', 'pendente_totp'):
            g.pop(k, None)


def guardar_pre_login(u, proximo):
    """Senha certa de conta com app autenticador: guarda quem é (no cookie assinado) até o código ser digitado."""
    _limpar(CHAVES_TI)
    session['pre_login'] = {'login': u['login'], 'versao': u['versao'], 'ate': time.time() + PRE_LOGIN_S,
                            'proximo': proximo}


def pre_login():
    p = session.get('pre_login')
    if not isinstance(p, dict) or p.get('ate', 0) < time.time():
        session.pop('pre_login', None)
        return None
    return p


def entrar_colaborador(p):
    """Abre a sessão do portal (sessão longa). Mantém a do TI, se houver; troca o token de CSRF."""
    ti = {k: session[k] for k in CHAVES_TI if k in session}
    session.clear()
    session.update(ti)
    session.permanent = True
    session['colab'] = p['email']
    session['colab_versao'] = p['versao']
    session['colab_ate'] = time.time() + ext().config.colab_sessao_dias * 86400
    g.pop('colaborador', None)


def sair():
    """Sai da área do TI (encerra a sessão no servidor; mantém o portal e os chamados que o navegador abriu)."""
    token = session.get('sid')
    if token:
        with ext().banco.conexao() as conn:
            sessoes.encerrar_token(conn, token, None)
    _limpar(CHAVES_TI)
    for k in ('usuario_ti', 'sessao_ti', 'pendente_totp'):
        g.pop(k, None)


def sair_colaborador():
    _limpar(CHAVES_COLAB)
    g.pop('colaborador', None)


def eleitor():
    """Quem vota no "isso ajudou?": o e-mail da conta ou um identificador aleatório deste navegador."""
    p = colaborador_atual()
    if p:
        return p['email']
    if 'eleitor' not in session:
        session['eleitor'] = 'nav-' + secrets.token_hex(8)
    return session['eleitor']


def destino_seguro(caminho, padrao):
    """Só caminhos locais ('/...'): nada de '//site', barra invertida ou caracteres de controle."""
    if (caminho and caminho.startswith('/') and not caminho.startswith('//') and '\\' not in caminho
            and not any(ord(ch) < 33 or ord(ch) == 127 for ch in caminho)):  # TAB/CR/LF virariam '//site'
        return caminho
    return padrao


def lembrar_chamado(chamado_id, abriu=True):
    """Guarda na sessão do navegador os chamados abertos/apoiados, para mostrar a tela de sucesso só a quem os fez.
    'abri' separa quem abriu (vê o e-mail de confirmação) de quem só deu +1."""
    lista = [i for i in session.get('meus_chamados', []) if i != chamado_id][-19:]
    session['meus_chamados'] = lista + [chamado_id]
    if abriu:
        session['abri'] = [i for i in session.get('abri', []) if i != chamado_id][-19:] + [chamado_id]
