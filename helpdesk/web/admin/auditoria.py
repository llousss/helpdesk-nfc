"""Auditoria: busca, detalhe antes/depois, verificação da cadeia de hash (com as âncoras de fora do banco) e CSV.
Ver a auditoria completa é ação sensível: pede reautenticação (senha + código do app)."""
from datetime import datetime

from flask import Response, render_template, request

from ...seguranca.permissoes import exige
from ...seguranca.reautenticacao import exige_reautenticacao
from ...seguranca.sessao import ator_atual, ext
from ...servicos import auditoria as svc
from ...servicos import backup
from . import bp


@bp.route('/admin/auditoria')
@exige('auditoria.ver')
@exige_reautenticacao
def auditoria():
    e = ext()
    filtros = svc.filtros_de(request.args)
    with e.banco.conexao() as conn:
        linhas, total, paginas = svc.buscar(conn, filtros, request.args.get('pagina', type=int) or 1)
        opcoes = svc.opcoes(conn)
        verificacao = svc.verificar_cadeia(conn, backup.ancoras(e.config))
    pagina = min(max(1, request.args.get('pagina', type=int) or 1), paginas)
    return render_template('admin_auditoria.html', linhas=linhas, total=total, paginas=paginas, pagina=pagina,
                           f=filtros, q=svc.consulta(filtros), opcoes=opcoes, v=verificacao,
                           conferida=datetime.now().astimezone())


@bp.route('/admin/auditoria.csv')
@exige('auditoria.ver')
@exige_reautenticacao
def auditoria_csv():
    filtros = svc.filtros_de(request.args)
    with ext().banco.conexao() as conn:
        texto, _linhas, _total = svc.exportar_csv(conn, ator_atual(), filtros)
    nome = f'auditoria-helpdesk-{datetime.now():%Y%m%d-%H%M}.csv'
    return Response(texto, mimetype='text/csv; charset=utf-8',
                    headers={'Content-Disposition': f'attachment; filename="{nome}"'})
