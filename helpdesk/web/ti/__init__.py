"""Área do TI (técnico e administrador): chamados (lista e tela do chamado com conversa), anexos, inventário, ranking,
etiquetas, avisos do portal, base de conhecimento e a própria senha.

As URLs continuam as da V1 (/admin, /status/<id>, /admin/equipamentos...), para favoritos e etiquetas não quebrarem.
"""
import os
from datetime import date

from flask import (
    Blueprint,
    Response,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)

from ...datas import agora, ha
from ...db.repositorios import anexos as repo_anexos
from ...db.repositorios import chamados as repo_chamados
from ...db.repositorios import conhecimento as repo_kb
from ...db.repositorios import equipamentos as repo_eq
from ...seguranca.permissoes import exige, pode
from ...seguranca.sessao import ator_atual, ext, usuario_atual
from ...servicos import anexos, categorias, conhecimento
from ...servicos import equipamentos as eqs

bp = Blueprint('ti', __name__)


# ---------------------------------------------------------------- anexos
# (fila, tela do chamado, incidentes e respostas prontas: web/ti/console.py)

@bp.route('/download-zip/<int:id>')
@exige('anexo.ver')
def baixar_anexos(id):
    e = ext()
    with e.banco.conexao() as conn:
        if not repo_chamados.obter(conn, id):
            return 'Chamado não encontrado', 404
        arquivo = anexos.zip_do_chamado(conn, e.config.upload_folder, id)
    if arquivo is None:
        return 'Nenhum anexo para baixar', 404
    return send_file(arquivo, mimetype='application/zip', as_attachment=True, download_name=f'chamado_{id}_anexos.zip')


@bp.route('/uploads/<filename>')
@exige('anexo.ver')
def anexo(filename):
    """Serve um anexo de chamado. Só arquivos registrados (e não excluídos) em chamados não excluídos."""
    e = ext()
    nome = os.path.basename(filename)
    with e.banco.conexao() as conn:
        if nome != filename or not repo_anexos.por_arquivo(conn, nome):
            abort(404)
    return send_from_directory(e.config.upload_folder, nome)


# ---------------------------------------------------------------- base de conhecimento

@bp.get('/admin/conhecimento')
@exige('conhecimento.editar')
def conhecimento_lista():
    with ext().banco.conexao() as conn:
        artigos = repo_kb.artigos(conn, so_publicados=False)
    return render_template('ti_conhecimento.html', artigos=artigos, rotulo_categoria=categorias.rotulo)


def _form_artigo(artigo_id=None):
    e = ext()
    salvos = []
    with e.banco.conexao() as conn:
        a = repo_kb.artigo(conn, artigo_id) if artigo_id else None
        if artigo_id and not a:
            abort(404)
        if request.method == 'POST':
            salvos, erros = anexos.salvar_lote(request.files.getlist('imagens[]'), e.config.upload_folder,
                                               so_imagens=True)
            if not erros:
                novo_id, erros = conhecimento.salvar_artigo(conn, ator_atual(), artigo_id, request.form, salvos)
                if novo_id and not erros:
                    flash('Artigo salvo.' + (' Já aparece na Ajuda do portal.' if request.form.get('publicado') else
                                             ' Ainda é rascunho: marque “Publicado” quando estiver pronto.'), 'ok')
                    return redirect(url_for('ti.artigo_editar', artigo_id=novo_id))
            anexos.apagar_arquivos(e.config.upload_folder, salvos)
            imgs = repo_kb.imagens(conn, artigo_id) if artigo_id else []
            return render_template('ti_artigo.html', a=a, valores=request.form, erros=erros, imagens=imgs,
                                   categorias=categorias.lista()), 400
        imgs = repo_kb.imagens(conn, artigo_id) if artigo_id else []
    return render_template('ti_artigo.html', a=a, valores=a or {'publicado': 0}, erros=[], imagens=imgs,
                           categorias=categorias.lista())


@bp.route('/admin/conhecimento/novo', methods=('GET', 'POST'))
@exige('conhecimento.editar')
def artigo_novo():
    return _form_artigo()


@bp.route('/admin/conhecimento/<int:artigo_id>', methods=('GET', 'POST'))
@exige('conhecimento.editar')
def artigo_editar(artigo_id):
    return _form_artigo(artigo_id)


@bp.post('/admin/conhecimento/<int:artigo_id>/excluir')
@exige('conhecimento.editar')
def artigo_excluir(artigo_id):
    with ext().banco.conexao() as conn:
        ok = conhecimento.excluir_artigo(conn, ator_atual(), artigo_id)
    flash('Artigo excluído.' if ok else 'Artigo não encontrado.', 'ok' if ok else 'erro')
    return redirect(url_for('ti.conhecimento_lista'))


@bp.post('/admin/conhecimento/<int:artigo_id>/imagem/<int:imagem_id>/excluir')
@exige('conhecimento.editar')
def artigo_imagem_excluir(artigo_id, imagem_id):
    with ext().banco.conexao() as conn:
        ok = conhecimento.excluir_imagem(conn, ator_atual(), artigo_id, imagem_id)
    flash('Imagem removida. Confira os números [foto N] dos passos.' if ok else 'Imagem não encontrada.',
          'ok' if ok else 'erro')
    return redirect(url_for('ti.artigo_editar', artigo_id=artigo_id))


# ---------------------------------------------------------------- inventário de equipamentos

@bp.get('/admin/equipamentos')
@exige('equipamento.ver')
def equipamentos():
    busca = (request.args.get('q') or '').strip()[:80]
    tipo = request.args.get('tipo', '') if request.args.get('tipo', '') in eqs.TIPOS else ''
    setor = (request.args.get('setor') or '').strip()[:60]
    situacao = request.args.get('situacao', 'ativos')
    if situacao not in ('ativos', 'inativos', 'todos'):
        situacao = 'ativos'
    with ext().banco.conexao() as conn:
        lista = repo_eq.listar(conn, busca, tipo, setor, situacao)
        resumo = repo_eq.resumo_inventario(conn)
        lista_setores = repo_eq.setores(conn)
    filtrando = bool(busca or tipo or setor or situacao != 'ativos')
    return render_template('equipamentos.html', equipamentos=lista, resumo=resumo, busca=busca, tipo=tipo,
                           setor=setor, situacao=situacao, setores=lista_setores, filtrando=filtrando)


def _form_equipamento(eq=None):
    """Cadastro (eq=None) e edição de equipamento."""
    with ext().banco.conexao() as conn:
        sugestao = repo_eq.proximo_codigo(conn)
        lista_setores = repo_eq.setores(conn)
        if request.method == 'POST':
            if eq is None:
                codigo, erros = eqs.cadastrar(conn, ator_atual(), request.form)
                if not erros and request.form.get('dispositivo') and pode(usuario_atual(), 'agente.vincular'):
                    # "Cadastrar como equipamento" (agente, fase 05)
                    from ...servicos import agente
                    try:
                        agente.vincular(conn, ator_atual(), request.form['dispositivo'], codigo)
                    except agente.ErroTela as erro:
                        flash(str(erro), 'erro')
                if not erros:
                    flash(f'{codigo} cadastrado. A etiqueta já pode ser impressa.', 'ok')
                    return redirect(url_for('ti.equipamento', codigo=codigo, novo=1))
            else:
                erros = eqs.editar(conn, ator_atual(), eq, request.form)
                if not erros:
                    flash('Alterações salvas.', 'ok')
                    return redirect(url_for('ti.equipamento', codigo=eq['codigo']))
            return render_template('equipamento_form.html', eq=eq, valores=dict(request.form), erros=erros,
                                   sugestao=sugestao, setores=lista_setores), 400
    valores = dict(eq) if eq else {'tipo': request.args.get('tipo', ''),
                                   'codigo': repo_eq.normalizar_codigo(request.args.get('codigo')),
                                   # preenchido pela máquina do agente ("Cadastrar como equipamento", fase 05)
                                   **{c: (request.args.get(c) or '')[:120] for c in ('nome', 'modelo', 'serie', 'ip',
                                                                                     'dispositivo')
                                      if request.args.get(c)}}
    return render_template('equipamento_form.html', eq=eq, valores=valores, erros=[], sugestao=sugestao,
                           setores=lista_setores)


@bp.route('/admin/equipamentos/novo', methods=['GET', 'POST'])
@exige('equipamento.editar')
def equipamento_novo():
    return _form_equipamento()


@bp.route('/admin/equipamentos/<codigo>/editar', methods=['GET', 'POST'])
@exige('equipamento.editar')
def equipamento_editar(codigo):
    with ext().banco.conexao() as conn:
        eq = repo_eq.obter(conn, codigo) or abort(404)
    return _form_equipamento(eq)


@bp.post('/admin/equipamentos/<codigo>/ativo')
@exige('equipamento.editar')
def equipamento_ativo(codigo):
    ativo = request.form.get('ativo') == '1'
    cod = repo_eq.normalizar_codigo(codigo)
    with ext().banco.conexao() as conn:
        if not eqs.definir_ativo(conn, ator_atual(), cod, ativo):
            abort(404)
    flash(f'{cod} reativado: a etiqueta volta a abrir chamados.' if ativo else
          f'{cod} desativado: a etiqueta passa a mostrar “equipamento desativado” e o histórico continua guardado.',
          'ok')
    return redirect(url_for('ti.equipamento', codigo=cod))


@bp.get('/admin/equipamentos/<codigo>')
@exige('equipamento.ver')
def equipamento(codigo):
    with ext().banco.conexao() as conn:
        eq = repo_eq.obter(conn, codigo) or abort(404)
        if codigo != eq['codigo']:
            return redirect(url_for('ti.equipamento', codigo=eq['codigo']))
        hist = repo_chamados.historico_equipamento(conn, eq['codigo'])
    agora_txt = agora()
    abertos = [c for c in hist if c['status'] in repo_chamados.ABERTOS][::-1]
    limite = ha(180)
    recentes = [c for c in hist if c['data_hora'] >= limite]
    horas_6m = sum(h for h in (repo_chamados.horas_parado(c, agora_txt) for c in recentes) if h is not None)
    sem_data = sum(1 for c in recentes if c['status'] == repo_chamados.CONCLUIDO and not c['data_conclusao'])
    return render_template('equipamento.html', eq=eq, hist=hist, abertos=abertos, recentes=recentes,
                           horas_6m=horas_6m, sem_data=sem_data, novo=request.args.get('novo') == '1',
                           mais_um=sum(len(c['mais_um']) for c in hist))


# ---------------------------------------------------------------- importação / exportação CSV

@bp.route('/admin/equipamentos/importar', methods=['GET', 'POST'])
@exige('equipamento.importar')
def equipamentos_importar():
    if request.method == 'GET':
        return render_template('equipamentos_importar.html', previa=None)
    etapa = request.form.get('etapa', 'previa')
    if etapa == 'confirmar':
        texto = request.form.get('conteudo', '')
    else:
        arq = request.files.get('arquivo')
        if not arq or not arq.filename:
            flash('Escolha o arquivo CSV.', 'erro')
            return render_template('equipamentos_importar.html', previa=None), 400
        bruto = arq.read(2 * 1024 * 1024 + 1)
        if len(bruto) > 2 * 1024 * 1024:
            flash('Arquivo grande demais (máximo 2 MB).', 'erro')
            return render_template('equipamentos_importar.html', previa=None), 400
        texto = eqs.decodificar(bruto)
    with ext().banco.conexao() as conn:
        previa, aviso = eqs.analisar_importacao(conn, texto)
        if not previa:
            flash(aviso or 'Nada para importar.', 'erro')
            return render_template('equipamentos_importar.html', previa=None), 400
        if etapa != 'confirmar':
            return render_template('equipamentos_importar.html', previa=previa, aviso=aviso, conteudo=texto,
                                   n_novos=sum(1 for p in previa if p['acao'] == 'novo'),
                                   n_atualiza=sum(1 for p in previa if p['acao'] == 'atualiza'),
                                   n_erros=sum(1 for p in previa if p['acao'] == 'erro'))
        codigos = eqs.importar(conn, ator_atual(), previa)
    ignoradas = sum(1 for p in previa if p['acao'] == 'erro')
    flash(f'Importação concluída: {len(codigos)} equipamento(s) gravado(s)'
          + (f', {ignoradas} linha(s) com erro ignorada(s)' if ignoradas else '') + '.', 'ok')
    session['ultima_importacao'] = codigos[:1000]
    return redirect(url_for('ti.equipamentos', importados=len(codigos)))


@bp.get('/admin/equipamentos/modelo.csv')
@exige('equipamento.importar')
def equipamentos_modelo():
    return Response(eqs.modelo_csv(), mimetype='text/csv; charset=utf-8',
                    headers={'Content-Disposition': 'attachment; filename=modelo-equipamentos.csv'})


@bp.get('/admin/equipamentos/exportar.csv')
@exige('equipamento.exportar')
def equipamentos_exportar():
    with ext().banco.conexao() as conn:
        lista = repo_eq.listar(conn, situacao='todos')
    return Response(eqs.exportar_csv(lista), mimetype='text/csv; charset=utf-8',
                    headers={'Content-Disposition': f'attachment; filename=inventario-ti-{date.today():%Y%m%d}.csv'})


# ---------------------------------------------------------------- ranking e etiquetas

@bp.get('/admin/ranking')
@exige('relatorio.operacional')
def ranking():
    dias = request.args.get('dias', 180, type=int)
    dias = dias if dias in (30, 90, 180, 365) else 180
    with ext().banco.conexao() as conn:
        linhas = repo_chamados.ranking(conn, dias)
        comuns = repo_chamados.problemas_mais_comuns(conn, dias)
    maximo = max([r['total'] for r in linhas] or [1]) or 1
    com_chamado = [r for r in linhas if r['total']]
    return render_template('ranking.html', linhas=linhas, maximo=maximo, comuns=comuns, dias=dias,
                           com_chamado=com_chamado, total=sum(r['total'] for r in linhas),
                           horas=sum(r['horas'] for r in linhas))


@bp.route('/admin/etiquetas', methods=['GET', 'POST'])
@exige('etiqueta.imprimir')
def etiquetas():
    codigos = request.values.getlist('c')
    if request.values.get('importados') == '1':
        codigos = session.get('ultima_importacao', [])
    tamanho = 'p' if request.values.get('tamanho') == 'p' else 'g'
    with ext().banco.conexao() as conn:
        lista = repo_eq.por_codigos(conn, codigos[:1000]) if codigos else repo_eq.ativos(conn)
    return render_template('etiquetas.html', equipamentos=lista, tamanho=tamanho,
                           codigos=[e['codigo'] for e in lista], todos=not codigos)


# Módulos das fases 03/04 registram as rotas neste mesmo blueprint (console do TI e inventário).
from . import (  # noqa: E402,F401
    acoes,
    cartaz,
    console,
    conta,
    dispositivos,
    inventario,
    notificacoes,
    relatorios,
)
