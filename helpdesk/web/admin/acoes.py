"""Política das ações remotas (fase 06): chave geral, ações ligadas, sub-redes/reservados/DHCP e prazo da rede.

Desligar a chave geral é o botão de emergência: basta ser administrador (sem reautenticação, para ser rápido) e
cancela o que ainda não foi entregue; o agente passa a recusar qualquer ação na próxima conversa (~1 min).
Ligar e mudar a política pedem reautenticação.
"""
from flask import flash, redirect, render_template, request, url_for

from ...db.repositorios import acoes as repo
from ...seguranca.permissoes import exige
from ...seguranca.reautenticacao import exige_reautenticacao
from ...seguranca.sessao import ator_atual, ext
from ...servicos import acoes
from . import bp


@bp.get('/admin/acoes/politica')
@exige('agente.gerenciar')
def acoes_politica():
    e = ext()
    with e.banco.conexao() as conn:
        pol = acoes.politica(conn)
        cont = repo.contagem(conn)
    return render_template('admin_acoes.html', pol=pol, catalogo=[acoes.CATALOGO[k] for k in acoes.ORDEM],
                           modo=e.config.agente_modo, https=request.is_secure,
                           exige_https=e.config.acoes_exigem_https,
                           abertas=sum(cont.get(s, 0) for s in repo.ABERTAS))


@bp.post('/admin/acoes/politica')
@exige('agente.gerenciar')
@exige_reautenticacao
def acoes_politica_salvar():
    try:
        with ext().banco.conexao() as conn:
            acoes.salvar_politica(conn, ator_atual(), request.form)
    except acoes.Erro as erro:
        flash(str(erro), 'erro')
    else:
        flash('Política das ações remotas salva (fica no histórico das configurações).', 'ok')
    return redirect(url_for('admin.acoes_politica'))


@bp.post('/admin/acoes/ligar')
@exige('agente.gerenciar')
@exige_reautenticacao
def acoes_ligar():
    with ext().banco.conexao() as conn:
        acoes.chave_geral(conn, ator_atual(), True)
    flash('Ações remotas LIGADAS. As máquinas ficam sabendo em até ~1 minuto.', 'ok')
    return redirect(url_for('admin.acoes_politica'))


@bp.post('/admin/acoes/desligar')
@exige('agente.gerenciar')
def acoes_desligar():
    with ext().banco.conexao() as conn:
        n = acoes.chave_geral(conn, ator_atual(), False)
    flash('Ações remotas DESLIGADAS: nada mais é entregue e as máquinas recusam qualquer ação.'
          + (f' {n} ação(ões) na fila cancelada(s).' if n else ''), 'ok')
    return redirect(request.form.get('volta') == 'fila' and url_for('ti.acoes_fila') or
                    url_for('admin.acoes_politica'))
