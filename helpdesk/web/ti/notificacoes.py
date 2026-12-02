"""Notificações do TI (fase 07): sino (lista e "marcar como lidas"), preferências da pessoa e exportação dos
relatórios para planilha."""
from flask import Response, abort, flash, redirect, render_template, request, url_for

from ...db.repositorios import chamados as repo_chamados
from ...db.repositorios import fila as repo_fila
from ...db.repositorios import notificacoes as repo
from ...seguranca.permissoes import exige
from ...seguranca.sessao import ator_atual, ext, usuario_ti
from ...servicos import atendimento, exportar, fila, grupos, sla
from ...servicos import preferencias as prefs
from ...servicos.auditoria import auditar
from ...servicos.portal import titulo
from . import bp


def _para():
    u = usuario_ti()
    if not u:
        abort(403)
    return f"ti:{u['login']}", u


def link_seguro(link):
    """Só caminho interno (/admin/...): nada de URL de fora vinda do banco."""
    return link if isinstance(link, str) and link.startswith('/') and not link.startswith('//') else None


@bp.route('/admin/notificacoes', methods=['GET', 'POST'])
@exige('conta.propria')
def notificacoes():
    para, u = _para()
    e = ext()
    with e.banco.conexao() as conn:
        if request.method == 'POST':
            acao = request.form.get('acao')
            if acao == 'lidas':
                repo.marcar_lidas(conn, para)
                flash('Tudo marcado como lido.', 'ok')
            elif acao == 'prefs':
                try:
                    novo = prefs.do_formulario(request.form, prefs.EVENTOS_TI, prefs.CANAIS_TI, com_resumo=True)
                except ValueError as erro:
                    flash(str(erro), 'erro')
                    return redirect(url_for('ti.notificacoes', _anchor='preferencias'))
                antes = repo.prefs_usuario(conn, u['login'])
                repo.salvar_prefs_usuario(conn, u['login'], novo)
                auditar(conn, ator_atual(), 'conta.notificacoes', 'usuario', u['login'], {'prefs': antes},
                        {'prefs': novo})
                flash('Preferências de notificação salvas.', 'ok')
            return redirect(url_for('ti.notificacoes'))
        lista = repo.internas(conn, para)
        p = prefs.ti(repo.prefs_usuario(conn, u['login']))
    return render_template('ti_notificacoes.html', lista=lista, p=p, EVENTOS=prefs.EVENTOS_TI, CANAIS=prefs.CANAIS_TI,
                           NOMES_CANAL=prefs.NOMES_CANAL, tem_email=bool(u.get('email')),
                           resumo_hora=e.config.resumo_hora)


@bp.get('/admin/notificacoes/<int:interna_id>')
@exige('conta.propria')
def notificacao_abrir(interna_id):
    para, _ = _para()
    with ext().banco.conexao() as conn:
        n = repo.interna(conn, para, interna_id)
        if not n:
            abort(404)
        repo.marcar_lidas(conn, para, interna_id)
    return redirect(link_seguro(n['link']) or url_for('ti.notificacoes'))


# ---------------------------------------------------------------- exportação (planilha)

def _arquivo(dados, mime, nome):
    return Response(dados, mimetype=mime, headers={'Content-Disposition': f'attachment; filename="{nome}"',
                                                   'X-Content-Type-Options': 'nosniff'})


@bp.get('/admin/ranking.<formato>')
@exige('relatorio.operacional')
def ranking_exportar(formato):
    if formato not in exportar.TIPOS:
        abort(404)
    dias = request.args.get('dias', 180, type=int)
    dias = dias if dias in (30, 90, 180, 365) else 180
    with ext().banco.conexao() as conn:
        linhas = [{'codigo': r['equipamento']['codigo'], 'nome': r['equipamento']['nome'],
                   'tipo': r['equipamento']['tipo'], 'setor': r['equipamento']['setor'],
                   'local': r['equipamento']['local'], 'total': r['total'], 'horas': round(r['horas'], 1)}
                  for r in repo_chamados.ranking(conn, dias)]
        auditar(conn, ator_atual(), 'relatorio.exportar', 'relatorio', 'ranking', None,
                {'formato': formato, 'dias': dias, 'linhas': len(linhas)})
    return _arquivo(*exportar.gerar(formato, f'ranking-{dias}d', exportar.COLUNAS_RANKING, linhas, 'Ranking'))


@bp.get('/admin/chamados.<formato>')
@exige('relatorio.operacional')
def chamados_exportar(formato):
    """A fila com os mesmos filtros da tela (até 10 mil linhas)."""
    if formato not in exportar.TIPOS:
        abort(404)
    u = usuario_ti()
    with ext().banco.conexao() as conn:
        equipe = atendimento.tecnicos(conn)
        f = fila.ler_filtros(request.args, [t['login'] for t in equipe], [g['id'] for g in grupos.ativos(conn)])
        lista = repo_fila.listar(conn, f, u['login'], limite=10000)
        if f['visao'] == 'atrasados':  # a visão filtra pelo SLA, que é calculado fora do SQL (como em fila.montar)
            lista = [c for c in atendimento.anexar_sla(conn, lista)
                     if c.get('sla') and c['sla']['principal']['estado'] == sla.ESTOURADO]
        linhas = [dict(c, titulo=titulo(c)) for c in lista]
        auditar(conn, ator_atual(), 'relatorio.exportar', 'relatorio', 'chamados', None,
                {'formato': formato, 'filtros': fila.consulta(f), 'linhas': len(linhas)})
    return _arquivo(*exportar.gerar(formato, 'chamados', exportar.COLUNAS_CHAMADOS, linhas, 'Chamados'))
