"""Relatórios do TI (fase 08): painel do dia, onde dói, desempenho, inventário e custo, com exportação.

Rotas finas: os números saem de servicos/relatorios.py; a tela e a planilha usam as mesmas linhas (TABELAS).
Permissões: as abas operacionais pedem `relatorio.operacional` (técnico e administrador); "Inventário e custo", a
carga por técnico e os comentários das avaliações, `relatorio.todos` (só administrador), checado aqui no servidor.
"""
from flask import abort, render_template, request

from ...seguranca.permissoes import exige, pode
from ...seguranca.sessao import ator_atual, ext, usuario_atual
from ...servicos import categorias, exportar
from ...servicos import relatorios as svc
from ...servicos.auditoria import auditar
from . import bp
from .notificacoes import _arquivo


def _tela(modelo, aba, calcular, com_periodo=True):
    with ext().banco.conexao() as conn:
        f = svc.filtros(conn, request.args)
        d = calcular(conn, f)
    return render_template(modelo, aba=aba, f=f, d=d, setores=f['setores'], com_periodo=com_periodo,
                           CATEGORIAS=categorias.lista(incluir_inativas=True), ATALHOS=svc.ATALHOS,
                           NOMES_ATALHO=svc.NOMES_ATALHO, TABELAS=svc.TABELAS, consulta=svc.consulta,
                           texto_uteis=svc.texto_uteis, reais=svc.reais, numero=svc.numero, texto_pct=svc.texto_pct)


@bp.get('/admin/relatorios')
@exige('relatorio.operacional')
def relatorios():
    """Hoje: o painel do dia (sem período; setor e categoria valem)."""
    return _tela('relatorios_hoje.html', 'hoje', svc.hoje, com_periodo=False)


@bp.get('/admin/relatorios/onde-doi')
@exige('relatorio.operacional')
def relatorios_onde_doi():
    return _tela('relatorios_onde_doi.html', 'onde_doi', svc.onde_doi)


@bp.get('/admin/relatorios/desempenho')
@exige('relatorio.operacional')
def relatorios_desempenho():
    ver_tudo = pode(usuario_atual(), 'relatorio.todos')
    return _tela('relatorios_desempenho.html', 'desempenho',
                 lambda conn, f: svc.desempenho(conn, f, ver_tudo=ver_tudo))


@bp.get('/admin/relatorios/custo')
@exige('relatorio.todos')
def relatorios_custo():
    return _tela('relatorios_custo.html', 'custo', svc.custo)


@bp.get('/admin/relatorios/<tabela>.<formato>')
@exige('relatorio.operacional')
def relatorios_exportar(tabela, formato):
    """Uma tabela do relatório em CSV ou Excel, com os mesmos filtros da tela. Auditado."""
    t = svc.TABELAS.get(tabela)
    if t is None or formato not in exportar.TIPOS:
        abort(404)
    if t.restrita and not pode(usuario_atual(), 'relatorio.todos'):
        abort(403)
    with ext().banco.conexao() as conn:
        f = svc.filtros(conn, request.args)
        linhas = t.funcao(conn, f)
        auditar(conn, ator_atual(), 'relatorio.exportar', 'relatorio', tabela, None,
                {'formato': formato, 'filtros': svc.filtros_auditoria(f), 'linhas': len(linhas)})
    return _arquivo(*exportar.gerar(formato, f'relatorio-{tabela.replace("_", "-")}', list(t.colunas), linhas,
                                    t.titulo[:31]))
