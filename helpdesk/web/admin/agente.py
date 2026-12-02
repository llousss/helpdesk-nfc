"""Administração do agente das máquinas (fase 05): códigos de registro, instalação, versões assinadas, coleta e
alertas, revogação de dispositivos. Gerar código e publicar/distribuir versão pedem reautenticação (senha + app)."""
import os

from flask import abort, flash, redirect, render_template, request, send_file, url_for

from ...db.repositorios import agente as repo
from ...seguranca import assinatura as ass
from ...seguranca.permissoes import exige
from ...seguranca.reautenticacao import exige_reautenticacao
from ...seguranca.sessao import ator_atual, ext
from ...servicos import agente, agente_versoes, configuracoes
from . import bp


def _url_servidor(cfg):
    return cfg.https_url or cfg.url_etiquetas


def _tela(codigo_novo=None, status=200):
    e = ext()
    with e.banco.conexao() as conn:
        _, publica, origem = agente.chave_servidor(conn, e.config)
        registros = repo.registros(conn)
        versoes = repo.versoes(conn)
        alvo = repo.versao_alvo(conn)
        cfg_agente = agente.config_agente(conn)
        n_disp = conn.execute('SELECT COUNT(*) FROM dispositivos WHERE revogado_em IS NULL').fetchone()[0]
        por_versao = [dict(r) for r in conn.execute(
            'SELECT COALESCE(versao_agente, ?) AS versao, COUNT(*) AS n FROM dispositivos WHERE revogado_em IS NULL '
            'GROUP BY 1 ORDER BY 1 DESC', ('?',))]
    for r in registros:
        r['situacao'] = agente.situacao_codigo(r)
    return render_template('admin_agente.html', publica=publica, origem=origem,
                           digital=ass.impressao_digital(publica), publicacao=e.config.agente_chave_publicacao,
                           digital_publicacao=ass.impressao_digital(e.config.agente_chave_publicacao),
                           registros=registros, versoes=versoes, alvo=alvo, cfg=cfg_agente, n_disp=n_disp,
                           por_versao=por_versao, servidor=_url_servidor(e.config), modo=e.config.agente_modo,
                           codigo_novo=codigo_novo), status


@bp.get('/admin/agente', endpoint='agente')
@exige('agente.gerenciar')
def agente_tela():
    return _tela()


@bp.post('/admin/agente/codigos')
@exige('agente.gerenciar')
@exige_reautenticacao
def agente_gerar_codigo():
    f = request.form
    try:
        with ext().banco.conexao() as conn:
            codigo = agente.gerar_codigo(conn, ator_atual(), f.get('tipo', 'unico'), f.get('rotulo', ''),
                                         f.get('validade_horas'), f.get('usos_max'))
    except agente.ErroTela as erro:
        flash(str(erro), 'erro')
        return redirect(url_for('admin.agente'))
    return _tela(codigo_novo=codigo)  # o código aparece só nesta resposta (no banco fica o hash)


@bp.post('/admin/agente/codigos/<int:registro_id>/revogar')
@exige('agente.gerenciar')
def agente_revogar_codigo(registro_id):
    with ext().banco.conexao() as conn:
        ok = agente.revogar_codigo(conn, ator_atual(), registro_id)
    flash('Código revogado: nenhuma máquina nova entra com ele.' if ok else 'Esse código já estava revogado.',
          'ok' if ok else 'erro')
    return redirect(url_for('admin.agente') + '#codigos')


@bp.post('/admin/agente/config')
@exige('agente.gerenciar')
def agente_config():
    try:
        with ext().banco.conexao() as conn:
            configuracoes.salvar_agente(conn, ator_atual(), request.form)
    except configuracoes.Erro as erro:
        flash(str(erro), 'erro')
    else:
        flash('Configuração do agente salva. As máquinas recebem na próxima vida (cerca de 1 minuto).', 'ok')
    return redirect(url_for('admin.agente') + '#coleta')


@bp.post('/admin/agente/versoes')
@exige('agente.gerenciar')
@exige_reautenticacao
def agente_enviar_versao():
    e = ext()
    try:
        with e.banco.conexao() as conn:
            versao = agente_versoes.publicar(conn, ator_atual(), e.config, request.files.get('pacote'),
                                             request.files.get('assinatura'), request.form.get('notas', ''))
    except agente.ErroTela as erro:
        flash(str(erro), 'erro')
    else:
        flash(f'Versão {versao} recebida e conferida. Para as máquinas instalarem, clique em “Distribuir”.', 'ok')
    return redirect(url_for('admin.agente') + '#versoes')


@bp.post('/admin/agente/versoes/<int:versao_id>/<acao>')
@exige('agente.gerenciar')
@exige_reautenticacao
def agente_versao_acao(versao_id, acao):
    if acao not in ('distribuir', 'parar', 'retirar'):
        abort(404)
    try:
        with ext().banco.conexao() as conn:
            if acao == 'distribuir':
                agente_versoes.definir_alvo(conn, ator_atual(), versao_id)
            elif acao == 'parar':
                agente_versoes.definir_alvo(conn, ator_atual(), None)
            else:
                agente_versoes.retirar(conn, ator_atual(), versao_id)
    except agente.ErroTela as erro:
        flash(str(erro), 'erro')
    else:
        flash({'distribuir': 'Distribuindo: cada máquina se atualiza na próxima vida e volta sozinha para a anterior '
                             'se a nova não responder.',
               'parar': 'Distribuição parada. As máquinas ficam na versão em que estão.',
               'retirar': 'Versão retirada.'}[acao], 'ok')
    return redirect(url_for('admin.agente') + '#versoes')


@bp.get('/admin/agente/versoes/<int:versao_id>/pacote')
@exige('agente.gerenciar')
def agente_baixar_pacote(versao_id):
    """Pacote para instalar manualmente (o mesmo zip que as máquinas baixam, com o instalar.ps1 dentro)."""
    e = ext()
    with e.banco.conexao() as conn:
        v = repo.versao(conn, versao_id) or abort(404)
    arquivo = agente_versoes.caminho(e.config.upload_folder, v)
    if not os.path.isfile(arquivo):
        abort(404)
    return send_file(arquivo, mimetype='application/zip', as_attachment=True, download_name=v['arquivo'])


@bp.post('/admin/dispositivos/<dispositivo_id>/revogar')
@exige('agente.gerenciar')
def dispositivo_revogar(dispositivo_id):
    with ext().banco.conexao() as conn:
        ok = agente.revogar(conn, ator_atual(), dispositivo_id)
    flash('Máquina revogada: o agente dela não consegue mais mandar dados.' if ok else 'Já estava revogada.',
          'ok' if ok else 'erro')
    return redirect(url_for('ti.dispositivo', dispositivo_id=dispositivo_id))
