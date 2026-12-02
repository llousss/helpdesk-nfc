"""Reautenticação: ação sensível pede de novo senha + código do app autenticador, com validade curta.

Uso nas rotas (abaixo do @exige):

    @bp.route('/admin/auditoria')
    @exige('auditoria.ver')
    @exige_reautenticacao
    def auditoria(): ...

Sem reautenticação válida: GET vai para /conta/confirmar (e volta para a mesma página); POST não é repetido
(volta para a página de onde veio depois de confirmar). Ações sensíveis: ação remota de alto risco, mudar perfil,
ver a auditoria completa, exportar/anonimizar dados pessoais, redefinir o TOTP de outra pessoa.
"""
from functools import wraps

from flask import flash, redirect, request, url_for

from ..datas import agora

VALIDADE_MIN = 5


def reautenticado():
    """A sessão atual confirmou senha + código há menos de VALIDADE_MIN minutos?"""
    from .sessao import sessao_servidor
    s = sessao_servidor()
    return bool(s and s.get('reauth_ate') and s['reauth_ate'] > agora())


def _volta():
    if request.method == 'GET':
        return request.full_path.rstrip('?')
    ref = request.referrer or ''
    host = request.host_url
    return ref[len(host) - 1:] if ref.startswith(host) else None


def exige_reautenticacao(view):
    @wraps(view)
    def interno(*a, **kw):
        if not reautenticado():
            if request.method != 'GET':
                flash('Por segurança, confirme sua senha e o código do app autenticador e repita a ação.', 'erro')
            return redirect(url_for('ti.confirmar_identidade', proximo=_volta()))
        return view(*a, **kw)
    interno.reautenticacao = True
    return interno
