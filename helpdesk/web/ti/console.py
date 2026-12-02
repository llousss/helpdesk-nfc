"""Console do TI (fase 03): fila com visões/filtros/quadro, ações em massa, atualização ao vivo (SSE), tela do
chamado (responder, nota interna, assumir, prioridade, mesclar, dividir, concluir com solução), incidentes e
respostas prontas. Rotas finas: as regras ficam em servicos/atendimento.py, fila.py, conhecimento.py.

Pedidos feitos pelo JavaScript da fila (cabeçalho X-HD-Fetch) recebem JSON {ok, msg}; os outros, flash + redirect.
"""
import json
import time

from flask import Response, abort, current_app, flash, jsonify, redirect, render_template, request, session, url_for

from ...db.repositorios import chamados as repo_chamados
from ...db.repositorios import conhecimento as repo_kb
from ...db.repositorios import console as repo_console
from ...db.repositorios import equipamentos as repo_eq
from ...db.repositorios import fila as repo_fila
from ...db.repositorios import mensagens as repo_msg
from ...seguranca.permissoes import exige, pode
from ...seguranca.sessao import ator_atual, destino_seguro, ext, usuario_atual
from ...servicos import acesso, anexos, atendimento, categorias, configuracoes, conhecimento, fila, grupos, portal, sla
from ...servicos import chamados as svc
from ..colaborador import tarefas_leves
from . import bp

ERROS = (atendimento.Erro, fila.Erro, portal.Erro, svc.Erro, conhecimento.Erro, grupos.Erro)


def _por_fetch():
    return request.headers.get('X-HD-Fetch') == '1'


def _resposta(msg, ok=True, volta=None, status=None, extra=None):
    """JSON para o JavaScript da fila; flash + redirect para formulário comum."""
    if _por_fetch():
        return jsonify({'ok': ok, 'msg': msg, **(extra or {})}), status or (200 if ok else 400)
    flash(msg, 'ok' if ok else 'erro')
    return redirect(volta or url_for('ti.chamados'))


def _volta(padrao=None):
    return destino_seguro(request.form.get('volta'), padrao or url_for('ti.chamados'))


def _ids_do_form():
    return request.form.getlist('ids') or request.form.get('ids_txt', '').split(',')


# ---------------------------------------------------------------- fila

@bp.route('/admin')
@exige('chamado.ver')
def chamados():
    """Fila do TI: visões prontas, filtros combináveis, lista densa ou quadro (kanban). ?parcial=1: só o miolo
    (a atualização ao vivo troca a lista sem recarregar a página)."""
    eu = usuario_atual()
    tarefas_leves()
    with ext().banco.conexao() as conn:
        equipe = atendimento.tecnicos(conn)
        lista_grupos = grupos.ativos(conn)
        f = fila.ler_filtros(request.args, [t['login'] for t in equipe], [g['id'] for g in lista_grupos])
        dados = fila.montar(conn, f, eu['login'], request.args.get('page', 1, type=int))
        ultimo = repo_console.ultimo_evento(conn)
        if request.args.get('parcial') == '1':
            return render_template('_fila_conteudo.html', f=f, d=dados, equipe=equipe, fila=fila,
                                   NOMES_PRIORIDADE=sla.NOMES_PRIORIDADE, ultimo_evento=ultimo, grupos=lista_grupos)
        filtros_salvos = repo_console.filtros(conn, eu['login']) if pode(eu, 'filtro.salvar') else []
        setores = repo_fila.setores(conn)
        incidentes = repo_kb.avisos_ativos(conn, so_publicos=False)
        regras_conc, causas = atendimento.regras_conclusao(conn)
        eq_filtro = repo_eq.obter(conn, f['equip']) if f['equip'] else None
    return render_template('ti_fila.html', f=f, d=dados, equipe=equipe, fila=fila, filtros_salvos=filtros_salvos,
                           setores=setores, incidentes=incidentes, CATEGORIAS=categorias.lista(),
                           NOMES_PRIORIDADE=sla.NOMES_PRIORIDADE, VISOES=fila.VISOES, causas=causas,
                           regras_conc=regras_conc, ultimo_evento=ultimo, eq_filtro=eq_filtro,
                           consulta_atual=fila.consulta(f), grupos=lista_grupos)


@bp.get('/admin/eventos')
@exige('chamado.ver')
def eventos():
    """Atualização ao vivo (Server-Sent Events). Cada conexão dura até HD_SSE_SEGUNDOS (25 s) e o navegador reconecta
    sozinho com Last-Event-ID: assim nenhuma thread do Waitress fica presa para sempre. Só manda nº do chamado e o
    tipo do evento (a lista/tela busca o resto com a sessão normal)."""
    banco = ext().banco
    duracao = current_app.config.get('HD_SSE_SEGUNDOS', 25)
    try:
        ultimo = int(request.headers.get('Last-Event-ID') or request.args.get('desde') or -1)
    except ValueError:
        ultimo = -1
    if ultimo < 0:
        with banco.conexao() as conn:
            ultimo = repo_console.ultimo_evento(conn)

    def gerar(ultimo=ultimo):
        # o id de base vai logo no início: na reconexão o navegador manda Last-Event-ID e nada se perde no intervalo
        yield f'retry: 2000\nid: {ultimo}\n\n'
        fim = time.monotonic() + duracao
        ping = time.monotonic()
        conn = banco.conectar()  # uma conexão por stream (só leitura, sem transação aberta)
        try:
            while True:
                lista = repo_console.eventos_depois(conn, ultimo)
                if lista:
                    ultimo = lista[-1]['id']
                    dados = [{'chamado': e['chamado_id'], 'tipo': e['tipo']} for e in lista]
                    yield f'id: {ultimo}\nevent: chamados\ndata: {json.dumps(dados)}\n\n'
                elif time.monotonic() - ping > 10:
                    ping = time.monotonic()
                    yield ': ainda aqui\n\n'
                if time.monotonic() >= fim:
                    break
                time.sleep(2)
        finally:
            conn.close()

    return Response(gerar(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})


@bp.post('/admin/fila/massa')
@exige('chamado.ver')
def massa():
    """Ações em massa da fila: assumir, atribuir, situação, prioridade, mesclar, ligar a incidente."""
    e = ext()
    eu = usuario_atual()
    acao = request.form.get('acao', '')
    permissao = {'assumir': 'chamado.assumir', 'atribuir': 'chamado.atribuir', 'status': 'chamado.status',
                 'prioridade': 'chamado.prioridade', 'mesclar': 'chamado.mesclar', 'incidente': 'aviso.publicar',
                 'grupo': 'chamado.atribuir'}
    if acao not in permissao:
        return _resposta('Escolha uma ação.', False, _volta())
    if not pode(eu, permissao[acao]):
        abort(403)
    ids = _ids_do_form()
    msgs = []
    try:
        with e.banco.conexao() as conn:
            if acao == 'assumir':
                n, msgs = atendimento.assumir(conn, ator_atual(), e.correio, ids)
                texto = f'{n} chamado(s) com você.'
            elif acao == 'atribuir':
                n = atendimento.atribuir(conn, ator_atual(), ids, request.form.get('responsavel'))
                texto = f'{n} chamado(s) atribuído(s).'
            elif acao == 'status':
                n, msgs = atendimento.mudar_status_lote(conn, ator_atual(), e.correio, ids, request.form.get('status'),
                                                        request.form.get('solucao'), request.form.get('causa'))
                texto = f'{n} chamado(s) agora: {(request.form.get("status") or "").lower()}.'
            elif acao == 'prioridade':
                n = atendimento.definir_prioridade(conn, ator_atual(), ids, request.form.get('prioridade'))
                texto = f'Prioridade ajustada em {n} chamado(s).'
            elif acao == 'grupo':
                n = grupos.definir_do_chamado(conn, ator_atual(), ids, request.form.get('grupo_id'))
                texto = f'Grupo atualizado em {n} chamado(s).'
            elif acao == 'mesclar':
                principal = request.form.get('principal', type=int)
                n = atendimento.mesclar(conn, ator_atual(), principal, ids)
                texto = f'{n} chamado(s) juntado(s) ao #{principal}.'
            else:
                aviso_id = request.form.get('aviso_id', type=int)
                n = atendimento.ligar_incidente(conn, ator_atual(), ids, aviso_id)
                texto = f'{n} chamado(s) ligado(s) ao incidente.' if aviso_id else 'Chamados desligados.'
    except ERROS as erro:
        return _resposta(str(erro), False, _volta())
    e.correio.enviar(msgs)
    return _resposta(texto, True, _volta())


@bp.post('/admin/filtros')
@exige('filtro.salvar')
def filtro_salvar():
    consulta = fila.limpar_consulta(request.form.get('consulta'))
    try:
        with ext().banco.conexao() as conn:
            fila.salvar_filtro(conn, ator_atual(), request.form.get('nome'), consulta)
    except fila.Erro as erro:
        flash(str(erro), 'erro')
    else:
        flash('Filtro salvo: ele aparece em cima da fila, só para você.', 'ok')
    return redirect(url_for('ti.chamados') + ('?' + consulta if consulta else ''))


@bp.post('/admin/filtros/<int:filtro_id>/excluir')
@exige('filtro.salvar')
def filtro_excluir(filtro_id):
    with ext().banco.conexao() as conn:
        ok = fila.excluir_filtro(conn, ator_atual(), filtro_id)
    flash('Filtro apagado.' if ok else 'Filtro não encontrado.', 'ok' if ok else 'erro')
    return redirect(url_for('ti.chamados'))


# ---------------------------------------------------------------- tela do chamado

@bp.get('/admin/chamado/<int:chamado_id>')
@exige('chamado.ver')
def chamado(chamado_id):
    eu = usuario_atual()
    with ext().banco.conexao() as conn:
        c = repo_chamados.obter(conn, chamado_id) or abort(404)
        atendimento.anexar_sla(conn, [c])
        lateral = atendimento.painel_lateral(conn, c)
        msgs = portal.conversa_ti(conn, chamado_id)
        mesclados = repo_fila.mesclados_em(conn, chamado_id)
        for m in mesclados:  # a conversa dos duplicados aparece aqui, marcada com o nº de origem
            for x in portal.conversa_ti(conn, m['id']):
                msgs.append({**x, 'de_chamado': m['id']})
            msgs.append({'id': 0, 'tipo': 'colaborador', 'autor': m['nome'], 'autor_id': m['email'],
                         'texto': m['descricao'], 'criado_em': m['data_hora'], 'anexos': [], 'de_chamado': m['id'],
                         'abertura': True})
        msgs.sort(key=lambda x: (x['criado_em'] or '', x['id']))
        abertura = repo_msg.anexos_de_abertura(conn, chamado_id)
        pessoa = acesso.obter(conn, c['email'])
        incidentes = repo_kb.avisos_ativos(conn, so_publicos=False)
        aviso_ligado = repo_kb.aviso(conn, c['aviso_id']) if c['aviso_id'] else None
        equipe = atendimento.tecnicos(conn)
        lista_grupos = grupos.ativos(conn)
        grupo_atual = grupos.obter(conn, c['grupo_id']) if c.get('grupo_id') else None
        seguidores = repo_console.seguidores(conn, chamado_id)
        tempos = repo_console.tempos(conn, chamado_id)
        regras_agiram = repo_console.execucoes(conn, chamado_id)
        macros = [{**m, 'texto_pronto': atendimento.preencher(m['texto'], c, lateral['eq'], eu['nome'])}
                  for m in repo_console.macros(conn, eu['login'])] if pode(eu, 'macro.usar') else []
        regras_conc, causas = atendimento.regras_conclusao(conn)
        principal = repo_chamados.obter(conn, c['mesclado_em']) if c['mesclado_em'] else None
    c['situacao'] = portal.situacao(c)
    return render_template('ti_chamado.html', c=c, msgs=msgs, abertura=abertura, pessoa=pessoa, incidentes=incidentes,
                           aviso_ligado=aviso_ligado, equipe=equipe, seguidores=seguidores, tempos=tempos,
                           tempo_total=sum(t['minutos'] for t in tempos), regras_agiram=regras_agiram, macros=macros,
                           causas=causas, regras_conc=regras_conc, mesclados=mesclados, principal=principal,
                           eu=eu, NOMES_PRIORIDADE=sla.NOMES_PRIORIDADE, CATEGORIAS=categorias.lista(),
                           max_anexos=anexos.MAX_POR_ENVIO, rascunho=session.pop('rascunho_ti', None),
                           seguindo=any(s['login'] == eu['login'] for s in seguidores), grupos=lista_grupos,
                           grupo_atual=grupo_atual, **lateral)


def _depois_do_chamado(chamado_id, ancora=''):
    return url_for('ti.chamado', chamado_id=chamado_id) + ancora


@bp.post('/status/<int:id>')
@exige('chamado.status')
def mudar_status(id):
    """Muda a situação. Concluir pede solução e causa (Configurações) e, se marcado, cria o rascunho do artigo."""
    e = ext()
    novo = request.form.get('status', '')
    volta = _volta()
    msgs, artigo_id = [], None
    try:
        with e.banco.conexao() as conn:
            if not repo_chamados.obter(conn, id):
                abort(404)
            if novo == svc.CONCLUIDO:
                msgs = atendimento.concluir(conn, ator_atual(), e.correio, id, request.form.get('solucao'),
                                            request.form.get('causa'))
                if request.form.get('artigo') == '1' and pode(usuario_atual(), 'conhecimento.editar'):
                    try:
                        artigo_id = atendimento.artigo_da_solucao(conn, ator_atual(), id)
                    except atendimento.Erro:
                        artigo_id = None  # sem solução escrita: conclui mesmo assim, sem artigo
            elif novo in svc.STATUS:
                _, msgs = svc.mudar_status(conn, ator_atual(), e.correio, repo_eq.obter, id, novo)
            else:
                return _resposta('Situação inválida.', False, volta)
    except ERROS as erro:
        return _resposta(str(erro), False, volta)
    e.correio.enviar(msgs)
    if artigo_id:
        flash(f'Chamado #{id} concluído. O rascunho do artigo está pronto para revisar.', 'ok')
        return redirect(url_for('ti.artigo_editar', artigo_id=artigo_id))
    return _resposta(f'Chamado #{id}: {novo.lower()}.', True, volta)


@bp.post('/admin/chamado/<int:chamado_id>/responder')
@exige('chamado.responder')
def responder(chamado_id):
    """Resposta ao colaborador ou nota interna (visualmente distintas), com anexos, resposta pronta, mudança de
    situação e tempo gasto opcionais. Concluir junto: a resposta vira a solução (e a causa é pedida)."""
    e = ext()
    eu = usuario_atual()
    interna = request.form.get('interna') == '1'
    status_depois = request.form.get('status_depois') or None
    if (interna and not pode(eu, 'chamado.nota_interna')) or (status_depois and not pode(eu, 'chamado.status')):
        abort(403)
    volta = url_for('ti.chamado', chamado_id=chamado_id)
    salvos = []
    tempo = (request.form.get('tempo_min') or '').strip()
    try:
        with e.banco.conexao() as conn:
            if not repo_chamados.obter(conn, chamado_id):
                abort(404)
            if status_depois == svc.CONCLUIDO:
                solucao = None if interna else request.form.get('texto')
                _, causa = atendimento.validar_conclusao(conn, solucao, request.form.get('causa'))
                atendimento.gravar_causa(conn, ator_atual(), chamado_id, causa)
            salvos, erros = anexos.salvar_lote(request.files.getlist('anexos[]'), e.config.upload_folder,
                                               repo_msg.total_anexos(conn, chamado_id))
            if erros:
                raise portal.Erro(' '.join(erros))
            msgs = portal.responder(conn, ator_atual(), e.correio, repo_eq.obter, chamado_id, request.form.get('texto'),
                                    interna, salvos, status_depois)
            if tempo and pode(eu, 'chamado.tempo'):
                atendimento.registrar_tempo(conn, ator_atual(), chamado_id, tempo)
    except ERROS as erro:
        anexos.apagar_arquivos(e.config.upload_folder, salvos)
        session['rascunho_ti'] = {'texto': (request.form.get('texto') or '')[:4000], 'interna': interna}
        flash(str(erro), 'erro')
        return redirect(volta + '#responder')
    except Exception:
        anexos.apagar_arquivos(e.config.upload_folder, salvos)
        raise
    e.correio.enviar(msgs)
    flash('Nota interna salva (só o TI vê).' if interna else 'Resposta enviada ao colaborador.', 'ok')
    return redirect(volta + '#fim')


@bp.post('/admin/chamado/<int:chamado_id>/assumir')
@exige('chamado.assumir')
def assumir(chamado_id):
    e = ext()
    try:
        with e.banco.conexao() as conn:
            _, msgs = atendimento.assumir(conn, ator_atual(), e.correio, [chamado_id],
                                          forcar=request.form.get('forcar') == '1')
    except ERROS as erro:
        return _resposta(str(erro), False, _volta(_depois_do_chamado(chamado_id)))
    e.correio.enviar(msgs)
    return _resposta(f'Chamado #{chamado_id} é seu.', True, _volta(_depois_do_chamado(chamado_id)))


@bp.post('/admin/chamado/<int:chamado_id>/atribuir')
@exige('chamado.atribuir')
def atribuir(chamado_id):
    try:
        with ext().banco.conexao() as conn:
            atendimento.atribuir(conn, ator_atual(), [chamado_id], request.form.get('responsavel'))
    except ERROS as erro:
        return _resposta(str(erro), False, _depois_do_chamado(chamado_id))
    return _resposta('Responsável atualizado.', True, _volta(_depois_do_chamado(chamado_id)))


@bp.post('/admin/chamado/<int:chamado_id>/grupo')
@exige('chamado.atribuir')
def grupo(chamado_id):
    """Põe o chamado num grupo/fila da equipe (ou tira)."""
    try:
        with ext().banco.conexao() as conn:
            grupos.definir_do_chamado(conn, ator_atual(), [chamado_id], request.form.get('grupo_id'))
    except ERROS as erro:
        return _resposta(str(erro), False, _depois_do_chamado(chamado_id))
    return _resposta('Grupo atualizado.', True, _volta(_depois_do_chamado(chamado_id)))


@bp.post('/admin/chamado/<int:chamado_id>/prioridade')
@exige('chamado.prioridade')
def prioridade(chamado_id):
    try:
        with ext().banco.conexao() as conn:
            atendimento.definir_prioridade(conn, ator_atual(), [chamado_id], request.form.get('prioridade'))
    except ERROS as erro:
        return _resposta(str(erro), False, _depois_do_chamado(chamado_id))
    return _resposta('Prioridade ajustada (as regras automáticas não mexem mais nela).', True,
                     _volta(_depois_do_chamado(chamado_id)))


@bp.post('/admin/chamado/<int:chamado_id>/categoria')
@exige('chamado.categoria')
def categoria(chamado_id):
    try:
        with ext().banco.conexao() as conn:
            atendimento.definir_categoria(conn, ator_atual(), chamado_id, request.form.get('categoria'))
    except ERROS as erro:
        return _resposta(str(erro), False, _depois_do_chamado(chamado_id))
    return _resposta('Categoria atualizada.', True, _depois_do_chamado(chamado_id))


@bp.post('/admin/chamado/<int:chamado_id>/seguir')
@exige('chamado.seguir')
def seguir(chamado_id):
    sim = request.form.get('seguir') != '0'
    try:
        with ext().banco.conexao() as conn:
            atendimento.seguir(conn, ator_atual(), chamado_id, sim)
    except ERROS as erro:
        return _resposta(str(erro), False, _depois_do_chamado(chamado_id))
    return _resposta('Você está seguindo este chamado (aparece na visão Seguindo).' if sim else
                     'Você deixou de seguir.', True, _depois_do_chamado(chamado_id))


@bp.post('/admin/chamado/<int:chamado_id>/mesclar')
@exige('chamado.mesclar')
def mesclar(chamado_id):
    """Este chamado é duplicado de outro (principal) — ou, com `juntar`, outros nºs vêm para este."""
    principal = request.form.get('principal', type=int)
    juntar = [x for x in (request.form.get('juntar') or '').replace('#', ' ').replace(',', ' ').split() if x.isdigit()]
    try:
        with ext().banco.conexao() as conn:
            if juntar:
                n = atendimento.mesclar(conn, ator_atual(), chamado_id, juntar)
                destino, texto = chamado_id, f'{n} chamado(s) juntado(s) aqui.'
            else:
                atendimento.mesclar(conn, ator_atual(), principal, [chamado_id])
                destino, texto = principal, f'#{chamado_id} juntado a este chamado.'
    except ERROS as erro:
        return _resposta(str(erro), False, _depois_do_chamado(chamado_id))
    return _resposta(texto, True, _depois_do_chamado(destino))


@bp.post('/admin/chamado/<int:chamado_id>/dividir')
@exige('chamado.dividir')
def dividir(chamado_id):
    try:
        with ext().banco.conexao() as conn:
            novo = atendimento.dividir(conn, ator_atual(), chamado_id, request.form.get('descricao'),
                                       request.form.get('categoria'), request.form.get('com_equipamento') == '1')
    except ERROS as erro:
        return _resposta(str(erro), False, _depois_do_chamado(chamado_id))
    return _resposta(f'Chamado #{novo} criado com essa parte do pedido (você é o responsável).', True,
                     _depois_do_chamado(novo))


@bp.post('/admin/chamado/<int:chamado_id>/tempo')
@exige('chamado.tempo')
def tempo(chamado_id):
    try:
        with ext().banco.conexao() as conn:
            minutos = atendimento.registrar_tempo(conn, ator_atual(), chamado_id, request.form.get('minutos', ''),
                                                  request.form.get('nota'))
    except ERROS as erro:
        return _resposta(str(erro), False, _depois_do_chamado(chamado_id))
    return _resposta(f'{minutos} min registrados.', True, _depois_do_chamado(chamado_id))


@bp.post('/admin/chamado/<int:chamado_id>/artigo')
@exige('conhecimento.editar')
def artigo(chamado_id):
    try:
        with ext().banco.conexao() as conn:
            artigo_id = atendimento.artigo_da_solucao(conn, ator_atual(), chamado_id)
    except ERROS as erro:
        return _resposta(str(erro), False, _depois_do_chamado(chamado_id))
    flash('Rascunho do artigo criado a partir da solução. Revise e marque “Publicado”.', 'ok')
    return redirect(url_for('ti.artigo_editar', artigo_id=artigo_id))


@bp.post('/admin/chamado/<int:chamado_id>/aviso')
@exige('aviso.publicar')
def ligar_aviso(chamado_id):
    aviso_id = request.form.get('aviso_id', type=int) or None
    try:
        with ext().banco.conexao() as conn:
            portal.ligar_aviso(conn, ator_atual(), chamado_id, aviso_id)
    except portal.Erro as erro:
        return _resposta(str(erro), False, _depois_do_chamado(chamado_id))
    return _resposta('Chamado ligado ao incidente: recebe as atualizações e a resolução dele.' if aviso_id else
                     'Chamado desligado do incidente.', True, _depois_do_chamado(chamado_id))


# ---------------------------------------------------------------- incidentes e avisos

@bp.route('/admin/avisos', methods=('GET', 'POST'))
@exige('aviso.publicar')
def avisos():
    e = ext()
    if request.method == 'POST':
        try:
            with e.banco.conexao() as conn:
                conhecimento.criar_aviso(conn, ator_atual(), request.form.get('titulo'), request.form.get('texto'),
                                         request.form.get('nivel'),
                                         request.form.get('publico') == '1' or 'publico_campo' not in request.form,
                                         request.form.get('equipamentos'))
        except conhecimento.Erro as erro:
            flash(str(erro), 'erro')
        else:
            flash('Incidente criado. Ligue os chamados afetados (na fila: selecione e “Ligar a incidente”).', 'ok')
        return redirect(url_for('ti.avisos'))
    with e.banco.conexao() as conn:
        lista = repo_kb.avisos_recentes(conn)
        for a in lista:
            a['chamados'] = conhecimento.chamados_do_aviso(conn, a['id']) if not a['encerrado_em'] else []
            a['equipamentos'] = repo_kb.equipamentos_do_aviso(conn, a['id'])
    return render_template('ti_avisos.html', avisos=lista, NIVEIS=conhecimento.NIVEIS)


@bp.post('/admin/avisos/<int:aviso_id>')
@exige('aviso.publicar')
def aviso_atualizar(aviso_id):
    """Atualização (vai de uma vez para os chamados ligados), equipamentos afetados, encerrar, ou RESOLVER: conclui
    todos os chamados ligados com a mesma mensagem e encerra."""
    e = ext()
    acao = request.form.get('acao') or ('encerrar' if request.form.get('encerrar') == '1' else 'atualizar')
    msgs = []
    try:
        with e.banco.conexao() as conn:
            if acao == 'resolver':
                n, msgs = conhecimento.resolver_incidente(conn, ator_atual(), e.correio, aviso_id,
                                                          request.form.get('texto'))
                texto = f'Incidente resolvido: {n} chamado(s) concluído(s) com a sua mensagem.'
            elif acao == 'equipamentos':
                codigos = conhecimento.definir_equipamentos(conn, ator_atual(), aviso_id,
                                                            request.form.get('equipamentos'))
                texto = (f'Equipamentos afetados: {", ".join(codigos)}. A etiqueta deles mostra o aviso.' if codigos
                         else 'Nenhum equipamento afetado.')
            else:
                n, msgs = conhecimento.atualizar_aviso(conn, ator_atual(), e.correio, aviso_id,
                                                       request.form.get('texto'), acao == 'encerrar')
                partes = []
                if n:
                    partes.append(f'atualização enviada para {n} chamado(s) ligado(s)')
                if acao == 'encerrar':
                    partes.append('aviso encerrado (saiu do portal)')
                texto = ('Pronto: ' + ' e '.join(partes) + '.') if partes else 'Aviso atualizado.'
    except conhecimento.Erro as erro:
        flash(str(erro), 'erro')
        return redirect(url_for('ti.avisos'))
    e.correio.enviar(msgs)
    flash(texto, 'ok')
    return redirect(url_for('ti.avisos'))


# ---------------------------------------------------------------- respostas prontas

@bp.route('/admin/respostas', methods=('GET', 'POST'))
@exige('macro.editar')
def respostas():
    eu = usuario_atual()
    admin = pode(eu, 'config.gerenciar')
    e = ext()
    if request.method == 'POST':
        try:
            with e.banco.conexao() as conn:
                atendimento.salvar_macro(conn, ator_atual(), None, request.form,
                                         da_equipe=admin and request.form.get('equipe') == '1')
        except atendimento.Erro as erro:
            flash(str(erro), 'erro')
        else:
            flash('Resposta pronta salva. Ela aparece no “Responder” de todo chamado.', 'ok')
        return redirect(url_for('ti.respostas'))
    with e.banco.conexao() as conn:
        lista = repo_console.macros(conn, eu['login'])
    return render_template('ti_respostas.html', macros=lista, admin=admin, VARIAVEIS=atendimento.VARIAVEIS,
                           pode_editar=lambda m: atendimento.pode_editar_macro(m, eu['login'], admin))


@bp.post('/admin/respostas/<int:macro_id>')
@exige('macro.editar')
def resposta_editar(macro_id):
    eu = usuario_atual()
    try:
        with ext().banco.conexao() as conn:
            if request.form.get('acao') == 'excluir':
                ok = atendimento.excluir_macro(conn, ator_atual(), macro_id, pode(eu, 'config.gerenciar'))
                flash('Resposta pronta apagada.' if ok else 'Resposta pronta não encontrada.', 'ok' if ok else 'erro')
            else:
                atendimento.salvar_macro(conn, ator_atual(), macro_id, request.form,
                                         da_equipe=pode(eu, 'config.gerenciar'))
                flash('Resposta pronta atualizada.', 'ok')
    except atendimento.Erro as erro:
        flash(str(erro), 'erro')
    return redirect(url_for('ti.respostas'))


# ---------------------------------------------------------------- atalhos para o contexto dos templates

@bp.app_context_processor
def contexto_console():
    def sla_classe(s):
        if not s:
            return 'sla-nenhum'
        return f'sla-{s["principal"]["estado"]}'
    return {'sla_resumo': sla.resumo, 'sla_classe': sla_classe, 'sla_minutos': sla.texto_minutos,
            'respondido_colab': fila.respondido_pelo_colaborador, 'em_texto_min': configuracoes.em_texto}
