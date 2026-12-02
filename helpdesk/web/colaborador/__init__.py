"""Portal do colaborador: entrar por código, "Meus chamados", página do chamado (conversa, reabrir, avaliar),
base de conhecimento ("Ajuda") e Preferências.

Rotas finas: regra de negócio em servicos/portal.py, servicos/acesso.py e servicos/conhecimento.py.
Acesso horizontal: o chamado é sempre buscado JÁ filtrado pelo e-mail de quem está logado (dono ou +1); de outra
pessoa ou inexistente dá o mesmo 404.
"""
import logging
import time

from flask import (
    Blueprint,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)

from ...datas import ha
from ...db.repositorios import conhecimento as repo_kb
from ...db.repositorios import equipamentos as repo_eq
from ...db.repositorios import mensagens as repo_msg
from ...db.repositorios import notificacoes as repo_notif
from ...db.repositorios import portal as repo_portal
from ...seguranca.permissoes import exige, pode, publica
from ...seguranca.sessao import (
    ator_colaborador,
    colaborador_atual,
    destino_seguro,
    eleitor,
    entrar_colaborador,
    ext,
    ip,
    sair_colaborador,
    usuario_ti,
)
from ...servicos import acesso, anexos, categorias, conhecimento, portal
from ...servicos import notificacoes as notif
from ...servicos import preferencias as prefs
from ...servicos.auditoria import auditar

log = logging.getLogger('helpdesk')
bp = Blueprint('colaborador', __name__)

_ULTIMA_LIMPEZA = {}


def tarefas_leves():
    """Encerra os "Resolvido" vencidos no máximo a cada 10 min por processo (idempotente: duas instâncias rodando
    ao mesmo tempo não fazem estrago, a trava de escrita do SQLite serializa)."""
    e = ext()
    agora_s = time.monotonic()
    if agora_s - _ULTIMA_LIMPEZA.get(e.config.db_path, -1e9) < 600:
        return
    _ULTIMA_LIMPEZA[e.config.db_path] = agora_s
    with e.banco.conexao() as conn:
        portal.fechar_vencidos(conn, e.config.fechar_resolvido_dias)


def _pessoa_ou_entrar():
    """Colaborador logado; sem ele (inclusive técnico logado só no TI), manda para a entrada por código."""
    p = colaborador_atual()
    if p is None:
        return None, redirect(url_for('colaborador.entrar', proximo=request.full_path.rstrip('?')
                                      if request.method == 'GET' else None))
    if not p['confirmado'] and request.endpoint not in ('colaborador.bem_vindo',):
        return None, redirect(url_for('colaborador.bem_vindo', proximo=request.full_path.rstrip('?')
                                      if request.method == 'GET' else None))
    return p, None


def _chamado_ou_404(conn, chamado_id, p):
    c = portal.obter(conn, chamado_id, p['email'])
    if c is None or not pode(p, 'chamado.proprio.ver', c):
        abort(404)
    return c


# ---------------------------------------------------------------- entrar por código

@bp.route('/entrar', methods=('GET', 'POST'))
@publica
def entrar():
    e = ext()
    proximo = destino_seguro(request.values.get('proximo'), url_for('colaborador.meus_chamados'))
    if colaborador_atual() and request.method == 'GET':
        return redirect(proximo)
    contexto = {'proximo': proximo, 'modo_teste': e.config.email_modo != 'smtp',
                'dominio': (_dominios(e) or [''])[0],
                'externo': e.config.portal_email_externo and request.values.get('externo') == '1',
                'pode_externo': e.config.portal_email_externo}
    if request.method == 'GET':
        return render_template('portal_entrar.html', passo='email', valor='', **contexto)
    valor = (request.form.get('email') or '').strip()[:120]
    try:
        email = acesso.normalizar_email(valor, _dominios(e), e.config.portal_email_externo)
    except acesso.Erro as erro:
        return render_template('portal_entrar.html', passo='email', valor=valor, erro=str(erro), **contexto), 400
    with e.banco.conexao() as conn:
        p = acesso.obter(conn, email)
        try:
            codigo = acesso.gerar_codigo(conn, e.config.secret_key, email, ip())
        except acesso.Erro as erro:
            if acesso.tem_codigo_valido(conn, email):  # pediu de novo cedo demais: usa o que já chegou
                return render_template('portal_entrar.html', passo='codigo', email=email, info=str(erro), **contexto)
            return render_template('portal_entrar.html', passo='email', valor=valor, erro=str(erro), **contexto), 429
    e.correio.enviar([acesso_msg(email, p, codigo)])
    log.info('Código de acesso pedido para %s (ip %s)', email, ip())
    return render_template('portal_entrar.html', passo='codigo', email=email, **contexto)


def _dominios(e):
    """Domínios aceitos na ordem do EMAIL_DOMINIOS (o primeiro completa quem digita só nome.sobrenome)."""
    return list(e.config.email_dominios_ordem)


def acesso_msg(email, p, codigo):
    nome = (p or {}).get('nome') or acesso.nome_do_email(email)
    return notif.codigo_acesso(email, nome, codigo, acesso.CODIGO_MINUTOS)


@bp.post('/entrar/codigo')
@publica
def entrar_codigo():
    e = ext()
    proximo = destino_seguro(request.values.get('proximo'), url_for('colaborador.meus_chamados'))
    contexto = {'proximo': proximo, 'modo_teste': e.config.email_modo != 'smtp'}
    try:
        email = acesso.normalizar_email(request.form.get('email'), _dominios(e), e.config.portal_email_externo)
    except acesso.Erro:
        return redirect(url_for('colaborador.entrar', proximo=proximo))
    if not e.limitador.permitir(('codigo', ip()), 30, 600):
        return render_template('portal_entrar.html', passo='codigo', email=email,
                               erro='Muitas tentativas deste aparelho. Espere alguns minutos.', **contexto), 429
    with e.banco.conexao() as conn:
        resultado = acesso.conferir_codigo(conn, e.config.secret_key, email, request.form.get('codigo'), ip())
        p = acesso.entrar(conn, email, ip()) if resultado == acesso.CERTO else None
    if p is None:
        time.sleep(0.3)  # curto: quem segura a força bruta são as 5 tentativas por código e o limite por IP
        status = 400 if resultado == acesso.ERRADO else 410
        return render_template('portal_entrar.html', passo='codigo', email=email, erro=acesso.MENSAGENS[resultado],
                               esgotado=resultado != acesso.ERRADO, **contexto), status
    entrar_colaborador(p)
    if not p['confirmado']:
        return redirect(url_for('colaborador.bem_vindo', proximo=proximo))
    return redirect(proximo)


@bp.route('/bem-vindo', methods=('GET', 'POST'))
@exige('chamado.proprio.ver')
def bem_vindo():
    """Primeiro acesso: confere o nome (o do e-mail vem sem acento) e o setor."""
    p, desvio = _pessoa_ou_entrar()
    if desvio:
        return desvio
    e = ext()
    proximo = destino_seguro(request.values.get('proximo'), url_for('colaborador.meus_chamados'))
    with e.banco.conexao() as conn:
        setores = repo_eq.setores(conn)
        antigos = len(repo_portal.meus(conn, p['email']))
        if request.method == 'POST':
            try:
                acesso.salvar_perfil(conn, ator_colaborador(p), p['email'], request.form.get('nome'),
                                     request.form.get('setor'))
            except acesso.Erro as erro:
                return render_template('portal_bem_vindo.html', p=p, setores=setores, proximo=proximo, antigos=antigos,
                                       erro=str(erro), valores=request.form), 400
            return redirect(proximo)
    return render_template('portal_bem_vindo.html', p=p, setores=setores, proximo=proximo, antigos=antigos,
                           valores={'nome': p['nome'], 'setor': p['setor'] or ''})


@bp.post('/sair')
@publica
def sair():
    sair_colaborador()
    flash('Você saiu. Para ver seus chamados de novo, entre com o código do e-mail.', 'ok')
    return redirect(url_for('publico.inicio'))


# ---------------------------------------------------------------- meus chamados

@bp.get('/meus-chamados')
@exige('chamado.proprio.ver')
def meus_chamados():
    p, desvio = _pessoa_ou_entrar()
    if desvio:
        return desvio
    tarefas_leves()
    with ext().banco.conexao() as conn:
        ativos, encerrados = portal.meus_chamados(conn, p['email'])
    return render_template('portal_meus.html', p=p, ativos=ativos, encerrados=encerrados)


@bp.get('/chamado/<int:chamado_id>')
@exige('chamado.proprio.ver')
def chamado(chamado_id):
    p, desvio = _pessoa_ou_entrar()
    if desvio:
        return desvio
    tarefas_leves()
    with ext().banco.conexao() as conn:
        c = _chamado_ou_404(conn, chamado_id, p)
        msgs = portal.conversa(conn, c)
        abertura = portal.anexos_de_abertura(conn, c)
        eq = repo_eq.obter(conn, c['equipamento_codigo']) if c['equipamento_codigo'] else None
        estado = portal.estado(conn, c)
        portal.marcar_visto(conn, c, p['email'])
    guardado = session.get('rascunho') or {}
    rascunho = session.pop('rascunho')['texto'] if guardado.get('id') == chamado_id else ''
    return render_template('portal_chamado.html', p=p, c=c, msgs=msgs, abertura=abertura, eq=eq, estado=estado,
                           dias_fechar=ext().config.fechar_resolvido_dias, max_anexos=anexos.MAX_POR_ENVIO,
                           rascunho=rascunho)


@bp.get('/chamado/<int:chamado_id>/estado')
@exige('chamado.proprio.ver')
def chamado_estado(chamado_id):
    """Para a página do chamado perceber novidade sem recarregar (nunca perde o que a pessoa está digitando)."""
    p = colaborador_atual()
    if p is None:
        abort(404)
    with ext().banco.conexao() as conn:
        c = _chamado_ou_404(conn, chamado_id, p)
        return jsonify(portal.estado(conn, c))


def _salvar_anexos(conn, c):
    e = ext()
    return anexos.salvar_lote(request.files.getlist('anexos[]'), e.config.upload_folder,
                              repo_msg.total_anexos(conn, c['id']))


@bp.post('/chamado/<int:chamado_id>/mensagem')
@exige('chamado.proprio.conversar')
def mensagem(chamado_id):
    p, desvio = _pessoa_ou_entrar()
    if desvio:
        return desvio
    e = ext()
    volta = url_for('colaborador.chamado', chamado_id=chamado_id)
    if not e.limitador.permitir(('msg', p['email']), 20, 600):
        flash('Muitas mensagens em pouco tempo. Espere alguns minutos.', 'erro')
        return redirect(volta)
    salvos = []
    try:
        with e.banco.conexao() as conn:
            c = _chamado_ou_404(conn, chamado_id, p)
            if not pode(p, 'chamado.proprio.conversar', c):
                abort(403)
            salvos, erros = _salvar_anexos(conn, c)
            if erros:
                raise portal.Erro(' '.join(erros))
            msgs = portal.enviar_mensagem(conn, ator_colaborador(p), e.correio, c, p, request.form.get('texto'),
                                          salvos)
    except portal.Erro as erro:
        anexos.apagar_arquivos(e.config.upload_folder, salvos)
        session['rascunho'] = {'id': chamado_id, 'texto': (request.form.get('texto') or '')[:4000]}
        flash(str(erro), 'erro')
        return redirect(volta + '#responder')
    except Exception:
        anexos.apagar_arquivos(e.config.upload_folder, salvos)
        raise
    e.correio.enviar(msgs)
    flash('Mensagem enviada. O TI recebe o aviso na hora.', 'ok')
    return redirect(volta + '#fim')


@bp.post('/chamado/<int:chamado_id>/reabrir')
@exige('chamado.proprio.avaliar')
def reabrir(chamado_id):
    p, desvio = _pessoa_ou_entrar()
    if desvio:
        return desvio
    e = ext()
    volta = url_for('colaborador.chamado', chamado_id=chamado_id)
    try:
        with e.banco.conexao() as conn:
            c = _chamado_ou_404(conn, chamado_id, p)
            msgs = portal.reabrir(conn, ator_colaborador(p), e.correio, c, p, request.form.get('texto'))
    except portal.Erro as erro:
        flash(str(erro), 'erro')
        return redirect(volta + '#confirmar')
    e.correio.enviar(msgs)
    flash('Chamado reaberto. O TI foi avisado de que ainda não resolveu.', 'ok')
    return redirect(volta)


@bp.post('/chamado/<int:chamado_id>/confirmar')
@exige('chamado.proprio.avaliar')
def confirmar(chamado_id):
    p, desvio = _pessoa_ou_entrar()
    if desvio:
        return desvio
    nota = request.form.get('nota', type=int)
    volta = url_for('colaborador.chamado', chamado_id=chamado_id)
    try:
        with ext().banco.conexao() as conn:
            c = _chamado_ou_404(conn, chamado_id, p)
            portal.confirmar(conn, ator_colaborador(p), c, p, nota, request.form.get('comentario'))
    except portal.Erro as erro:
        flash(str(erro), 'erro')
        return redirect(volta + '#confirmar')
    flash('Obrigado! Chamado encerrado.' + (' Sua avaliação ajuda o TI a melhorar.' if nota else ''), 'ok')
    return redirect(volta)


@bp.get('/chamado/<int:chamado_id>/anexo/<int:anexo_id>')
@exige('chamado.proprio.ver')
def anexo(chamado_id, anexo_id):
    """Anexo do chamado, só para o dono (quem deu +1 não vê anexos) e nunca anexo de nota interna."""
    p = colaborador_atual()
    if p is None:
        abort(404)
    e = ext()
    with e.banco.conexao() as conn:
        c = _chamado_ou_404(conn, chamado_id, p)
        a = repo_msg.anexo_publico(conn, chamado_id, anexo_id) if c['papel'] == 'dono' else None
    if not a:
        abort(404)
    resp = send_from_directory(e.config.upload_folder, a['arquivo'], mimetype=anexos.mimetype(a['arquivo']),
                               as_attachment=request.args.get('baixar') == '1',
                               download_name=a['nome_original'] or a['arquivo'])
    resp.headers['Cache-Control'] = 'private, max-age=3600'
    return resp


@bp.post('/chamado/<int:chamado_id>/mais-um')
@exige('chamado.apoiar')
def mais_um(chamado_id):
    """+1 a partir do aviso "já existe um chamado parecido" do Abrir chamado (só com login)."""
    p, desvio = _pessoa_ou_entrar()
    if desvio:
        return desvio
    e = ext()
    if not e.limitador.permitir(('mais_um', p['email']), 15, 600):
        flash('Muitas tentativas. Espere alguns minutos.', 'erro')
        return redirect(url_for('colaborador.meus_chamados'))
    with e.banco.conexao() as conn:
        situacao, msgs = portal.apoiar(conn, ator_colaborador(p), e.correio, chamado_id, p)
    e.correio.enviar(msgs)
    textos = {'ok': ('Pronto: você entrou no chamado #{n}. O TI sabe que mais gente está com o problema e você '
                     'recebe o aviso quando resolver.', 'ok'),
              'ja': ('Você já estava no chamado #{n}.', 'ok'),
              'proprio': ('O chamado #{n} é seu.', 'ok'),
              'fechado': ('O chamado #{n} acabou de ser resolvido. Se o problema continua, abra um novo.', 'erro'),
              'inexistente': ('Chamado não encontrado.', 'erro')}
    texto, cat = textos[situacao]
    flash(texto.format(n=chamado_id), cat)
    if situacao in ('ok', 'ja', 'proprio'):
        return redirect(url_for('colaborador.chamado', chamado_id=chamado_id))
    return redirect(url_for('publico.abrir_chamado'))


# ---------------------------------------------------------------- preferências

@bp.route('/preferencias', methods=('GET', 'POST'))
@exige('chamado.proprio.ver')
def preferencias():
    p, desvio = _pessoa_ou_entrar()
    if desvio:
        return desvio
    e = ext()
    wpp_ligado = e.config.wpp_modo != 'desligado'
    with e.banco.conexao() as conn:
        setores = repo_eq.setores(conn)
        if request.method == 'POST':
            if request.form.get('acao') == 'sair_todos':
                acesso.sair_de_todos(conn, ator_colaborador(p), p['email'])
                sair_colaborador()
                flash('Pronto: você saiu de todos os aparelhos. Entre de novo com um código.', 'ok')
                return redirect(url_for('colaborador.entrar'))
            try:
                acesso.salvar_perfil(conn, ator_colaborador(p), p['email'], request.form.get('nome'),
                                     request.form.get('setor'), notif_email=request.form.get('notif_email') == '1',
                                     notif_wpp=(request.form.get('notif_wpp') == '1') if wpp_ligado else None,
                                     telefone=request.form.get('telefone'))
                if request.form.get('tem_eventos') == '1':  # tabela "o que receber" (fase 07)
                    _salvar_prefs_eventos(conn, p, request.form, wpp_ligado)
            except (acesso.Erro, ValueError) as erro:
                return render_template('portal_preferencias.html', p=p, setores=setores, erro=str(erro),
                                       valores=request.form, wpp_ligado=wpp_ligado,
                                       dias_sessao=e.config.colab_sessao_dias, **_ctx_prefs(conn, p)), 400
            flash('Preferências salvas.', 'ok')
            return redirect(url_for('colaborador.preferencias'))
        ctx = _ctx_prefs(conn, p)
    return render_template('portal_preferencias.html', p=p, setores=setores, valores=p, wpp_ligado=wpp_ligado,
                           dias_sessao=e.config.colab_sessao_dias, **ctx)


def _ctx_prefs(conn, p):
    linha = repo_notif.prefs_colaboradores(conn, [p['email']]).get(p['email'].lower())
    return {'np': prefs.colab(linha['notif_prefs'] if linha else None), 'EVENTOS': prefs.EVENTOS_COLAB,
            'CANAIS': prefs.CANAIS_COLAB, 'NOMES_CANAL': prefs.NOMES_CANAL}


def _salvar_prefs_eventos(conn, p, form, wpp_ligado):
    import json
    novo = json.loads(prefs.do_formulario(form, prefs.EVENTOS_COLAB, prefs.CANAIS_COLAB))
    linha = repo_notif.prefs_colaboradores(conn, [p['email']]).get(p['email'].lower())
    antes = linha['notif_prefs'] if linha else None
    if not wpp_ligado:  # WhatsApp ainda desligado no sistema: a coluna não aparece; guarda a escolha antiga
        velho = prefs.colab(antes)['eventos']
        for ev, canais in novo['eventos'].items():
            if 'wpp' in velho.get(ev, ()):
                canais.append('wpp')
    texto = json.dumps(novo, ensure_ascii=False)
    if texto != antes:
        repo_notif.salvar_prefs_colaborador(conn, p['email'], texto)
        auditar(conn, ator_colaborador(p), 'colaborador.notificacoes', 'colaborador', p['email'], {'prefs': antes},
                {'prefs': texto})


# ---------------------------------------------------------------- sino (fase 07)

@bp.get('/avisos')
@exige('chamado.proprio.ver')
def avisos():
    p, desvio = _pessoa_ou_entrar()
    if desvio:
        return desvio
    with ext().banco.conexao() as conn:
        lista = repo_notif.internas(conn, f"colab:{p['email'].lower()}")
    return render_template('portal_avisos.html', p=p, lista=lista)


@bp.post('/avisos')
@exige('chamado.proprio.ver')
def avisos_lidos():
    p, desvio = _pessoa_ou_entrar()
    if desvio:
        return desvio
    with ext().banco.conexao() as conn:
        repo_notif.marcar_lidas(conn, f"colab:{p['email'].lower()}")
    flash('Tudo marcado como lido.', 'ok')
    return redirect(url_for('colaborador.avisos'))


@bp.get('/avisos/<int:interna_id>')
@exige('chamado.proprio.ver')
def aviso_abrir(interna_id):
    p, desvio = _pessoa_ou_entrar()
    if desvio:
        return desvio
    para = f"colab:{p['email'].lower()}"
    with ext().banco.conexao() as conn:
        n = repo_notif.interna(conn, para, interna_id)
        if not n:
            abort(404)
        repo_notif.marcar_lidas(conn, para, interna_id)
    link = n['link']
    destino = link if isinstance(link, str) and link.startswith('/chamado/') else url_for('colaborador.avisos')
    return redirect(destino)


# ---------------------------------------------------------------- base de conhecimento

@bp.get('/ajuda')
@exige('conhecimento.ver')
def ajuda():
    busca = (request.args.get('q') or '').strip()[:100]
    with ext().banco.conexao() as conn:
        artigos = conhecimento.buscar(conn, busca)
    return render_template('portal_ajuda.html', artigos=artigos, busca=busca)


@bp.get('/ajuda/agente-das-maquinas')
@exige('conhecimento.ver')
def ajuda_agente():
    """Aviso aos colaboradores sobre o agente das máquinas (LGPD, fase 05). Também linkado na aba Máquina."""
    from ...servicos import agente
    with ext().banco.conexao() as conn:
        coletar_usuario = agente.config_agente(conn)['coletar_usuario']
    return render_template('portal_agente.html', coletar_usuario=coletar_usuario)


@bp.get('/ajuda/sugestoes')
@exige('conhecimento.ver')
def sugestoes():
    """"Talvez isto resolva" e "já existe um chamado parecido" enquanto a pessoa escreve (Abrir chamado)."""
    texto = (request.args.get('q') or '').strip()[:300]
    categoria = request.args.get('categoria') or None
    equip = repo_eq.normalizar_codigo(request.args.get('equip'))
    from .. import f_quando
    p = colaborador_atual()
    with ext().banco.conexao() as conn:
        artigos = conhecimento.buscar(conn, texto, limite=3) if len(texto) >= 4 else []
        if not artigos and categoria and len(texto) < 4:
            artigos = conhecimento.buscar(conn, '', categoria=categoria, limite=2)
        parecidos = repo_portal.parecidos(conn, equip or None, categoria, (p or {}).get('setor'), ha(2),
                                          (p or {}).get('email'))
    return jsonify(
        artigos=[{'titulo': a['titulo'], 'resumo': a['resumo'] or '',
                  'url': url_for('colaborador.artigo', slug=a['slug'])} for a in artigos],
        # de equipamento: o problema já é público na etiqueta; sem equipamento, só a categoria (não a descrição)
        parecidos=[{'id': c['id'], 'pessoas': 1 + len(c['mais_um']),
                    'titulo': portal.titulo(c) if c['equipamento_codigo'] else
                    f'{categorias.rotulo(c["categoria"])}, aberto {f_quando(c["data_hora"])} por alguém do seu setor',
                    'situacao': portal.situacao(c)['texto'],
                    'acao': url_for('colaborador.mais_um', chamado_id=c['id']) if p else None} for c in parecidos],
        logado=bool(p),
        etiqueta=url_for('publico.etiqueta', codigo=equip) if equip and not p and parecidos else None)


@bp.get('/ajuda/<slug>')
@exige('conhecimento.ver')
def artigo(slug):
    with ext().banco.conexao() as conn:
        a = conhecimento.artigo_publico(conn, slug)
        if not a and pode(usuario_ti(), 'conhecimento.editar'):  # o TI pré-visualiza o rascunho
            a = repo_kb.artigo(conn, slug=slug)
        if not a:
            abort(404)
        imgs = conhecimento.imagens(conn, a['id'])
    passos, sobras = conhecimento.passos(a, imgs)
    votado = session.get('votos', {}).get(str(a['id']))
    return render_template('portal_artigo.html', a=a, passos=passos, sobras=sobras, votado=votado)


@bp.post('/ajuda/<slug>/voto')
@exige('conhecimento.ver')
def votar(slug):
    ajudou = request.form.get('ajudou') == '1'
    e = ext()
    with e.banco.conexao() as conn:
        a = conhecimento.artigo_publico(conn, slug) or abort(404)
        if not e.limitador.permitir(('voto', eleitor()), 10, 600):
            flash('Muitos votos em pouco tempo. Tente de novo daqui a alguns minutos.', 'erro')
            return redirect(url_for('colaborador.artigo', slug=slug) + '#voto')
        conhecimento.votar(conn, a['id'], eleitor(), ajudou)
    votos = dict(session.get('votos', {}))
    votos[str(a['id'])] = 1 if ajudou else 0
    session['votos'] = dict(list(votos.items())[-50:])
    if ajudou:
        flash('Que bom que ajudou!', 'ok')
    else:
        flash('Obrigado por avisar. Se ainda precisa de ajuda, abra um chamado: o TI resolve.', 'ok')
    return redirect(url_for('colaborador.artigo', slug=slug) + '#voto')


@bp.get('/ajuda/imagem/<int:imagem_id>')
@exige('conhecimento.ver')
def artigo_imagem(imagem_id):
    e = ext()
    with e.banco.conexao() as conn:
        img = repo_kb.imagem(conn, imagem_id)
    if not img or not (img['publicado'] or pode(usuario_ti(), 'conhecimento.editar')):
        abort(404)
    resp = send_from_directory(e.config.upload_folder, img['arquivo'], mimetype=anexos.mimetype(img['arquivo']))
    resp.headers['Cache-Control'] = 'public, max-age=86400'
    return resp
