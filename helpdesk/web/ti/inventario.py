"""Inventário completo (fase 03): anexos do equipamento, manutenção preventiva e suprimentos.

Registra as rotas no blueprint `ti` (importado no fim de web/ti/__init__.py). A ficha do equipamento continua na
rota `ti.equipamento`; os dados extras dela vêm de `inventario_ficha(eq)`, disponível nos templates.
"""
import os

from flask import abort, flash, redirect, render_template, request, send_from_directory, url_for

from ...db.repositorios import equipamentos as repo_eq
from ...db.repositorios import inventario as repo
from ...seguranca.permissoes import exige
from ...seguranca.sessao import ator_atual, ext
from ...servicos import inventario
from . import bp

MIMES = {'pdf': 'application/pdf', 'jpg': 'image/jpeg', 'png': 'image/png', 'gif': 'image/gif',
         'webp': 'image/webp', 'heic': 'image/heic'}


@bp.app_context_processor
def _contexto_inventario():
    def inventario_ficha(eq):
        with ext().banco.conexao() as conn:
            return inventario.ficha(conn, eq)
    return {'inventario_ficha': inventario_ficha, 'reais': inventario.reais, 'NOMES_CAMPO_MOV': inventario.NOMES_CAMPO}


def _ficha(codigo, ancora=''):
    return redirect(url_for('ti.equipamento', codigo=codigo) + ancora)


# ---------------------------------------------------------------- anexos do equipamento

@bp.post('/admin/equipamentos/<codigo>/anexos')
@exige('equipamento.editar')
def equipamento_anexar(codigo):
    e = ext()
    try:
        with e.banco.conexao() as conn:
            eq = repo_eq.obter(conn, codigo) or abort(404)
            n = inventario.salvar_anexos(conn, ator_atual(), eq['codigo'], request.files.getlist('arquivos[]'),
                                         e.config.upload_folder)
    except inventario.Erro as erro:
        flash(str(erro), 'erro')
        return _ficha(repo_eq.normalizar_codigo(codigo), '#anexos')
    flash(f'{n} arquivo(s) anexado(s) à ficha.', 'ok')
    return _ficha(eq['codigo'], '#anexos')


@bp.get('/admin/equipamentos/<codigo>/anexos/<int:anexo_eq_id>')
@exige('equipamento.ver')
def equipamento_anexo(codigo, anexo_eq_id):
    """Serve o anexo: PDF sempre como download (nunca abre como página do sistema); imagem abre no navegador."""
    e = ext()
    with e.banco.conexao() as conn:
        a = repo.anexo(conn, repo_eq.normalizar_codigo(codigo), anexo_eq_id) or abort(404)
    nome = os.path.basename(a['arquivo'])
    ext_arq = nome.rsplit('.', 1)[-1].lower()
    original = a['nome_original'] or nome
    if not original.lower().endswith('.' + ext_arq):
        original += '.' + ext_arq
    return send_from_directory(e.config.upload_folder, nome, mimetype=MIMES.get(ext_arq, 'application/octet-stream'),
                               as_attachment=a['tipo'] == 'pdf', download_name=original)


@bp.post('/admin/equipamentos/<codigo>/anexos/<int:anexo_eq_id>/excluir')
@exige('equipamento.editar')
def equipamento_anexo_excluir(codigo, anexo_eq_id):
    cod = repo_eq.normalizar_codigo(codigo)
    with ext().banco.conexao() as conn:
        ok = inventario.excluir_anexo(conn, ator_atual(), cod, anexo_eq_id)
    flash('Anexo removido da ficha.' if ok else 'Anexo não encontrado.', 'ok' if ok else 'erro')
    return _ficha(cod, '#anexos')


# ---------------------------------------------------------------- manutenção preventiva

@bp.post('/admin/equipamentos/<codigo>/manutencao')
@exige('manutencao.registrar')
def manutencao_criar(codigo):
    cod = repo_eq.normalizar_codigo(codigo)
    try:
        with ext().banco.conexao() as conn:
            if not repo_eq.obter(conn, cod):
                abort(404)
            inventario.criar_plano(conn, ator_atual(), cod, request.form)
    except inventario.Erro as erro:
        flash(str(erro), 'erro')
    else:
        flash('Manutenção preventiva programada. O TI recebe o lembrete quando faltar uma semana.', 'ok')
    return _ficha(cod, '#preventiva')


@bp.post('/admin/manutencao/<int:plano_id>/feita')
@exige('manutencao.registrar')
def manutencao_feita(plano_id):
    try:
        with ext().banco.conexao() as conn:
            p = inventario.registrar_feita(conn, ator_atual(), plano_id, request.form.get('nota'))
    except inventario.Erro as erro:
        flash(str(erro), 'erro')
        return redirect(url_for('ti.equipamentos'))
    flash(f'Registrado: {p["descricao"]} feita hoje. A próxima conta a partir de agora.', 'ok')
    return _ficha(p['codigo'], '#preventiva')


@bp.post('/admin/manutencao/<int:plano_id>/desativar')
@exige('manutencao.registrar')
def manutencao_desativar(plano_id):
    try:
        with ext().banco.conexao() as conn:
            p = inventario.desativar_plano(conn, ator_atual(), plano_id)
    except inventario.Erro as erro:
        flash(str(erro), 'erro')
        return redirect(url_for('ti.equipamentos'))
    flash(f'Lembrete de “{p["descricao"]}” desligado (o histórico continua na ficha).', 'ok')
    return _ficha(p['codigo'], '#preventiva')


# ---------------------------------------------------------------- suprimentos

@bp.get('/admin/suprimentos')
@exige('suprimento.ver')
def suprimentos():
    with ext().banco.conexao() as conn:
        lista = repo.suprimentos(conn)
        consumo = inventario.consumo_por_impressora(conn)
        movimentos = repo.movimentos_suprimento(conn)
        impressoras = conn.execute("SELECT codigo, nome, setor FROM equipamentos WHERE ativo = 1 "
                                   "ORDER BY tipo <> 'impressora', codigo").fetchall()
        preventivas = inventario.preventivas_pendentes(conn)
    for s in lista:
        s['baixo'] = inventario.estoque_baixo(s)
    return render_template('suprimentos.html', suprimentos=lista, consumo=consumo, movimentos=movimentos,
                           impressoras=impressoras, preventivas=preventivas,
                           n_baixo=sum(1 for s in lista if s['baixo']))


@bp.post('/admin/suprimentos')
@exige('suprimento.gerenciar')
def suprimento_criar():
    try:
        with ext().banco.conexao() as conn:
            inventario.criar_suprimento(conn, ator_atual(), request.form)
    except inventario.Erro as erro:
        flash(str(erro), 'erro')
    else:
        flash('Suprimento cadastrado.', 'ok')
    return redirect(url_for('ti.suprimentos'))


@bp.post('/admin/suprimentos/<int:suprimento_id>/movimento')
@exige('suprimento.gerenciar')
def suprimento_movimento(suprimento_id):
    try:
        with ext().banco.conexao() as conn:
            s = inventario.movimentar(conn, ator_atual(), suprimento_id, request.form)
    except inventario.Erro as erro:
        flash(str(erro), 'erro')
    else:
        aviso = ' Estoque baixo: hora de comprar.' if inventario.estoque_baixo(s) else ''
        flash(f'{s["nome"]}: agora {s["estoque"]} {s["unidade"]} em estoque.{aviso}', 'ok')
    return redirect(url_for('ti.suprimentos'))


@bp.post('/admin/equipamentos/<codigo>/troca-suprimento')
@exige('suprimento.gerenciar')
def equipamento_troca_suprimento(codigo):
    """Atalho da ficha: troca de toner nesta impressora = saída do estoque com o consumo registrado nela."""
    cod = repo_eq.normalizar_codigo(codigo)
    suprimento_id = request.form.get('suprimento', type=int)
    try:
        with ext().banco.conexao() as conn:
            if not repo_eq.obter(conn, cod):
                abort(404)
            s = inventario.movimentar(conn, ator_atual(), suprimento_id or 0,
                                      {'tipo': 'saida', 'quantidade': request.form.get('quantidade'),
                                       'equipamento': cod, 'nota': request.form.get('nota')})
    except inventario.Erro as erro:
        flash(str(erro), 'erro')
    else:
        aviso = ' Estoque baixo: hora de comprar.' if inventario.estoque_baixo(s) else ''
        flash(f'Troca registrada. {s["nome"]}: {s["estoque"]} {s["unidade"]} em estoque.{aviso}', 'ok')
    return _ficha(cod, '#suprimentos')


@bp.post('/admin/suprimentos/<int:suprimento_id>/editar')
@exige('suprimento.gerenciar')
def suprimento_editar(suprimento_id):
    try:
        with ext().banco.conexao() as conn:
            inventario.editar_suprimento(conn, ator_atual(), suprimento_id, request.form)
    except inventario.Erro as erro:
        flash(str(erro), 'erro')
    else:
        flash('Suprimento atualizado.', 'ok')
    return redirect(url_for('ti.suprimentos'))
