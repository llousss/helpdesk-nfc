"""Dispositivos (agente das máquinas, fase 05): lista com filtros, ficha da máquina e vínculo com o equipamento.

A aba Máquina da ficha do equipamento usa `maquina_do(eq)` (contexto dos templates). Registrar/revogar e versões do
agente ficam na área do admin (web/admin/agente.py).
"""
from flask import abort, flash, redirect, render_template, request, url_for

from ...db.repositorios import agente as repo
from ...db.repositorios import equipamentos as repo_eq
from ...seguranca.permissoes import exige
from ...seguranca.sessao import ator_atual, ext
from ...servicos import agente
from . import bp

SITUACOES = {'todos': 'Todos', 'online': 'Online', 'offline': 'Sem contato', 'alertas': 'Com alerta',
             'disco': 'Disco quase cheio', 'antivirus': 'Antivírus com problema', 'sem_vinculo': 'Sem equipamento',
             'revogados': 'Revogados'}


def ficha_maquina(conn, disp):
    d = agente.preparar(disp)
    d['mudancas'] = repo.mudancas(conn, disp['id'], 60)
    d['alertas_abertos'] = repo.alertas_abertos(conn, disp['id'])
    return d


@bp.app_context_processor
def _contexto_agente():
    def maquina_do(eq):
        with ext().banco.conexao() as conn:
            disp = repo.dispositivo_do_equipamento(conn, eq['codigo'])
            return ficha_maquina(conn, disp) if disp else None
    return {'maquina_do': maquina_do, 'gb': agente.gb, 'NOMES_REGRA': agente.NOMES_REGRA,
            'cfg_agente': lambda: _cfg()}


def _cfg():
    with ext().banco.conexao() as conn:
        return agente.config_agente(conn)


@bp.get('/admin/dispositivos')
@exige('agente.ver')
def dispositivos():
    busca = (request.args.get('q') or '').strip()[:80]
    situacao = request.args.get('situacao', 'todos')
    if situacao not in SITUACOES:
        situacao = 'todos'
    with ext().banco.conexao() as conn:
        cfg = agente.config_agente(conn)
        todos = repo.listar(conn, busca, revogados=situacao == 'revogados')
        resumo = agente.resumo(todos if not busca and situacao != 'revogados' else repo.listar(conn), cfg)
    lista = agente.filtrar(todos, situacao, cfg) if situacao != 'revogados' else todos
    lista = [agente.preparar(d) for d in lista]
    return render_template('dispositivos.html', dispositivos=lista, busca=busca, situacao=situacao,
                           SITUACOES=SITUACOES, resumo=resumo, cfg=cfg, modo=ext().config.agente_modo)


@bp.get('/admin/dispositivos/<dispositivo_id>')
@exige('agente.ver')
def dispositivo(dispositivo_id):
    with ext().banco.conexao() as conn:
        disp = repo.dispositivo(conn, dispositivo_id) or abort(404)
        m = ficha_maquina(conn, disp)
        sugestoes = agente.sugestoes(conn, disp) if not disp['equipamento_codigo'] else []
        eq = repo_eq.obter(conn, disp['equipamento_codigo']) if disp['equipamento_codigo'] else None
        cfg = agente.config_agente(conn)
    return render_template('dispositivo.html', m=m, eq=eq, sugestoes=sugestoes, cfg=cfg)


@bp.post('/admin/dispositivos/<dispositivo_id>/vincular')
@exige('agente.vincular')
def dispositivo_vincular(dispositivo_id):
    try:
        with ext().banco.conexao() as conn:
            codigo = agente.vincular(conn, ator_atual(), dispositivo_id, request.form.get('codigo', ''))
    except agente.ErroTela as e:
        flash(str(e), 'erro')
        return redirect(url_for('ti.dispositivo', dispositivo_id=dispositivo_id))
    flash(f'Máquina ligada a {codigo}. Os dados dela aparecem na aba Máquina da ficha.', 'ok')
    return redirect(url_for('ti.equipamento', codigo=codigo) + '#maquina')


@bp.post('/admin/dispositivos/<dispositivo_id>/desvincular')
@exige('agente.vincular')
def dispositivo_desvincular(dispositivo_id):
    with ext().banco.conexao() as conn:
        ok = agente.desvincular(conn, ator_atual(), dispositivo_id)
    flash('Máquina desligada do equipamento.' if ok else 'Essa máquina não estava ligada a nenhum equipamento.',
          'ok' if ok else 'erro')
    return redirect(url_for('ti.dispositivo', dispositivo_id=dispositivo_id))


@bp.get('/admin/dispositivos/<dispositivo_id>/cadastrar')
@exige('equipamento.editar')
def dispositivo_cadastrar(dispositivo_id):
    """"Cadastrar como equipamento": abre o formulário já preenchido com o que o agente sabe; ao salvar, liga."""
    with ext().banco.conexao() as conn:
        disp = repo.dispositivo(conn, dispositivo_id) or abort(404)
    d = agente.preparar(disp)
    inv = d['inventario'] or {}
    ips = [ip for a in inv.get('rede') or () for ip in a.get('ips') or () if ':' not in ip]
    tipo = 'notebook' if any(a.get('tipo') == 'wifi' for a in inv.get('rede') or ()) and \
        'book' in (inv.get('modelo') or '').lower() else 'computador'
    return redirect(url_for('ti.equipamento_novo', tipo=tipo, nome=disp['hostname'], serie=disp['serie'] or '',
                            modelo=' '.join(filter(None, (disp['fabricante'], disp['modelo']))),
                            ip=ips[0] if ips else (disp['ultimo_ip'] or ''), dispositivo=disp['id']))
