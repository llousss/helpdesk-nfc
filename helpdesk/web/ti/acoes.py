"""Ações remotas (fase 06): pedir (formulário e prévia), fila, página da ação ao vivo (SSE), cancelar, baixar o
pacote de diagnóstico. A política (chave geral, ações ligadas, sub-redes) fica em web/admin/acoes.py.

A rota declara a permissão mínima (`remoto.baixo_risco`); o serviço confere a do risco de cada ação (técnico não
pede alto risco) e a reautenticação. Ação de alto risco: a tela pede a confirmação de identidade ANTES do formulário
e, se ela vencer no meio, guarda o que foi digitado na sessão (rascunho) e volta para o formulário preenchido.
"""
import json
import time

from flask import Response, abort, current_app, flash, redirect, render_template, request, send_file, session, url_for

from ...db.repositorios import acoes as repo
from ...db.repositorios import agente as repo_agente
from ...db.repositorios import equipamentos as repo_eq
from ...seguranca.permissoes import exige, pode
from ...seguranca.reautenticacao import reautenticado
from ...seguranca.sessao import ator_atual, ext, usuario_atual
from ...servicos import acoes, agente
from . import bp

CAMPOS = ('motivo', 'chamado', 'limpar_fila', 'texto', 'aviso_min', 'adiamentos', 'adiar_min', 'agendar_para', 'mac',
          'modo', 'ip', 'mascara', 'gateway', 'dns1', 'dns2')
COM_PREVIA = ('rede_ip', 'reiniciar', 'desinstalar')


def _https():
    return request.is_secure


def _disp_ou_404(conn, dispositivo_id):
    disp = repo_agente.dispositivo(conn, dispositivo_id)
    if disp is None:
        abort(404)
    return disp


def _form_limpo(form):
    return {k: (form.get(k) or '')[:400] for k in CAMPOS if form.get(k) not in (None, '')}


@bp.app_context_processor
def _contexto_acoes():
    def acoes_da_maquina(dispositivo_id, limite=5):
        with ext().banco.conexao() as conn:
            return [acoes.preparar(a) for a in repo.listar(conn, dispositivo_id=dispositivo_id, limite=limite)]

    def acoes_disponiveis():
        with ext().banco.conexao() as conn:
            pol = acoes.politica(conn)
        return pol, acoes.disponiveis(usuario_atual(), pol)

    return {'acoes_da_maquina': acoes_da_maquina, 'acoes_disponiveis': acoes_disponiveis,
            'acao_classe': acoes.situacao_classe, 'RISCOS': acoes.RISCOS}


@bp.get('/admin/dispositivos/<dispositivo_id>/acoes/nova')
@exige('remoto.baixo_risco')
def acao_nova(dispositivo_id):
    tipo = request.args.get('tipo') or ''
    e = ext()
    with e.banco.conexao() as conn:
        disp = _disp_ou_404(conn, dispositivo_id)
        pol = acoes.politica(conn)
        eq = repo_eq.obter(conn, disp['equipamento_codigo']) if disp['equipamento_codigo'] else None
        recentes = [acoes.preparar(a) for a in repo.listar(conn, dispositivo_id=disp['id'], limite=8)]
        rede_andamento = repo.rede_em_andamento(conn)
    lista = acoes.disponiveis(usuario_atual(), pol)
    definicao = acoes.CATALOGO.get(tipo)
    if tipo and (definicao is None or definicao not in lista):
        if definicao is not None and not pode(usuario_atual(), definicao.permissao):
            abort(403)
        flash('Essa ação não está disponível (desligada na política ou desconhecida).', 'erro')
        return redirect(url_for('ti.acao_nova', dispositivo_id=dispositivo_id))
    if definicao and definicao.reautenticar and not reautenticado():
        return redirect(url_for('ti.confirmar_identidade', proximo=request.full_path.rstrip('?')))
    valores = {'chamado': request.args.get('chamado', '')[:10]}
    rascunho = session.get('acao_rascunho')
    if request.args.get('rascunho') and rascunho and rascunho.get('dispositivo') == disp['id'] \
            and rascunho.get('tipo') == tipo:
        valores = rascunho.get('form') or valores
        session.pop('acao_rascunho', None)
    m = agente.preparar(disp)
    return render_template('acao_nova.html', m=m, eq=eq, pol=pol, lista=lista, tipo=tipo, a=definicao,
                           valores=valores, adaptadores=acoes.adaptadores(disp) if tipo == 'rede_ip' else [],
                           recentes=recentes, modo=e.config.agente_modo, https_ok=_https() or not
                           e.config.acoes_exigem_https, rede_andamento=rede_andamento,
                           sugerir_reserva=acoes.sugerir_reserva(eq), limite_mensagem=acoes.LIMITE_MENSAGEM)


@bp.post('/admin/dispositivos/<dispositivo_id>/acoes')
@exige('remoto.baixo_risco')
def acao_pedir(dispositivo_id):
    tipo = request.form.get('tipo') or ''
    etapa = request.form.get('etapa') or 'confirmar'
    e = ext()
    form = _form_limpo(request.form)
    volta = url_for('ti.acao_nova', dispositivo_id=dispositivo_id, tipo=tipo)
    try:
        with e.banco.conexao() as conn:
            if etapa == 'revisar' and tipo in COM_PREVIA:
                p = acoes.previa(conn, usuario_atual(), dispositivo_id, tipo, form, e.config, reautenticado(), _https())
                m = agente.preparar(p['disp'])
                session['acao_rascunho'] = {'dispositivo': dispositivo_id, 'tipo': tipo, 'form': form}  # "corrigir"
                return render_template('acao_previa.html', p=p, m=m, tipo=tipo, form=form, modo=e.config.agente_modo)
            acao_id = acoes.pedir(conn, ator_atual(), usuario_atual(), dispositivo_id, tipo, form, e.config,
                                  reautenticado(), _https())
    except acoes.Proibido:
        abort(403)
    except acoes.PrecisaReautenticar:
        session['acao_rascunho'] = {'dispositivo': dispositivo_id, 'tipo': tipo, 'form': form}
        flash('Por segurança, confirme sua senha e o código do app autenticador. O que você digitou foi guardado.',
              'erro')
        return redirect(url_for('ti.confirmar_identidade',
                                proximo=url_for('ti.acao_nova', dispositivo_id=dispositivo_id, tipo=tipo, rascunho=1)))
    except acoes.Erro as erro:
        session['acao_rascunho'] = {'dispositivo': dispositivo_id, 'tipo': tipo, 'form': form}
        flash(str(erro), 'erro')
        return redirect(volta + '&rascunho=1' if tipo else volta)
    session.pop('acao_rascunho', None)
    with e.banco.conexao() as conn:
        a = repo.obter(conn, acao_id)
    quando = 'no horário agendado' if a['agendada_para'] else 'assim que a máquina estiver online (até ~1 min)'
    flash(f'Ação #{acao_id} na fila: será entregue {quando}.' + (' Modo simulação: a máquina só registra.'
                                                                  if a['simulacao'] else ''), 'ok')
    return redirect(url_for('ti.acao', acao_id=acao_id))


@bp.get('/admin/acoes')
@exige('agente.ver')
def acoes_fila():
    filtro = request.args.get('situacao', 'abertas')
    if filtro not in ('abertas', 'problemas', 'todas'):
        filtro = 'abertas'
    e = ext()
    with e.banco.conexao() as conn:
        lista = [acoes.preparar(a) for a in repo.listar(conn, None if filtro == 'todas' else filtro, limite=300)]
        cont = repo.contagem(conn)
        pol = acoes.politica(conn)
    numeros = {'abertas': sum(cont.get(s, 0) for s in repo.ABERTAS),
               'problemas': sum(cont.get(s, 0) for s in ('falhou', 'revertida', 'recusada', 'expirada')),
               'todas': sum(cont.values())}
    return render_template('acoes.html', lista=lista, filtro=filtro, numeros=numeros, pol=pol,
                           modo=e.config.agente_modo, online=agente.online)


@bp.get('/admin/acoes/<int:acao_id>')
@exige('agente.ver')
def acao(acao_id):
    e = ext()
    with e.banco.conexao() as conn:
        a = repo.obter(conn, acao_id) or abort(404)
        disp = repo_agente.dispositivo(conn, a['dispositivo_id'])
        eq = repo_eq.obter(conn, disp['equipamento_codigo']) if disp['equipamento_codigo'] else None
    a = acoes.preparar(a)
    diag = acoes.caminho_diagnostico(e.config.upload_folder, a) if a['acao'] == 'diagnostico' else None
    return render_template('acao.html', a=a, m=agente.preparar(disp), eq=eq, diag=bool(diag),
                           pode_cancelar=acoes.pode_cancelar(usuario_atual(), a))


@bp.get('/admin/acoes/<int:acao_id>/eventos')
@exige('agente.ver')
def acao_eventos(acao_id):
    """Situação ao vivo (SSE) da página da ação. Fecha em HD_SSE_SEGUNDOS ou quando a ação termina (o navegador
    reconecta sozinho enquanto ela estiver aberta)."""
    banco = ext().banco
    duracao = current_app.config.get('HD_SSE_SEGUNDOS', 25)
    with banco.conexao() as conn:
        if repo.obter(conn, acao_id) is None:
            abort(404)

    def gerar():
        yield 'retry: 2000\n\n'
        fim = time.monotonic() + duracao
        anterior = None
        conn = banco.conectar()
        try:
            while True:
                a = acoes.preparar(repo.obter(conn, acao_id))
                estado = {'situacao': a['situacao'], 'texto': a['situacao_txt'], 'classe': acoes.situacao_classe(
                    a['situacao']), 'resultado': a['resultado'] or '', 'aberta': a['aberta']}
                if estado != anterior:
                    anterior = estado
                    yield f'event: acao\ndata: {json.dumps(estado, ensure_ascii=False)}\n\n'
                if not a['aberta'] or time.monotonic() >= fim:
                    break
                time.sleep(1)
        finally:
            conn.close()

    return Response(gerar(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})


@bp.post('/admin/acoes/<int:acao_id>/cancelar')
@exige('remoto.baixo_risco')
def acao_cancelar(acao_id):
    try:
        with ext().banco.conexao() as conn:
            acoes.cancelar(conn, ator_atual(), usuario_atual(), acao_id)
    except acoes.Proibido:
        abort(403)
    except acoes.Erro as erro:
        flash(str(erro), 'erro')
    else:
        flash(f'Ação #{acao_id} cancelada: não vai mais para a máquina.', 'ok')
    return redirect(url_for('ti.acao', acao_id=acao_id))


@bp.get('/admin/acoes/<int:acao_id>/diagnostico')
@exige('remoto.medio_risco')
def acao_diagnostico(acao_id):
    e = ext()
    with e.banco.conexao() as conn:
        a = repo.obter(conn, acao_id) or abort(404)
    caminho = acoes.caminho_diagnostico(e.config.upload_folder, a) if a['acao'] == 'diagnostico' else None
    if not caminho:
        abort(404)
    return send_file(caminho, mimetype='application/zip', as_attachment=True,
                     download_name=f'diagnostico-acao-{acao_id}.zip')
