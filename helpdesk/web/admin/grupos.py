"""Grupos/filas da equipe de TI (fase 04): criar, renomear, desativar e escolher os membros."""
from flask import flash, redirect, render_template, request, url_for

from ...seguranca.permissoes import exige
from ...seguranca.sessao import ator_atual, ext
from ...servicos import atendimento, grupos
from . import bp

TEXTOS = {'criar': 'Grupo criado. Agora marque quem faz parte dele.', 'alterar': 'Grupo salvo.',
          'membros': 'Membros salvos.', 'ativar': 'Grupo reativado.',
          'desativar': 'Grupo desativado: some dos seletores, mas continua nos chamados antigos.'}


@bp.route('/admin/grupos', methods=['GET', 'POST'], endpoint='grupos')
@exige('equipe.gerenciar')
def grupos_tela():
    e = ext()
    valores = {}
    if request.method == 'POST':
        acao = request.form.get('acao', '')
        grupo_id = request.form.get('grupo_id', type=int)
        if acao not in TEXTOS:
            flash('Escolha o que fazer.', 'erro')
            return redirect(url_for('admin.grupos'))
        try:
            with e.banco.conexao() as conn:
                ator = ator_atual()
                if acao == 'criar':
                    valores = {'nome': request.form.get('nome', ''), 'descricao': request.form.get('descricao', '')}
                    grupo_id = grupos.criar(conn, ator, valores['nome'], valores['descricao'])
                elif acao == 'alterar':
                    grupos.alterar(conn, ator, grupo_id, nome=request.form.get('nome', ''),
                                   descricao=request.form.get('descricao', ''))
                elif acao == 'membros':
                    grupos.definir_membros(conn, ator, grupo_id, request.form.getlist('membros'))
                else:
                    grupos.alterar(conn, ator, grupo_id, ativo=acao == 'ativar')
        except grupos.Erro as erro:
            flash(str(erro), 'erro')
            if acao != 'criar':
                return redirect(url_for('admin.grupos'))
        else:
            flash(TEXTOS[acao], 'ok')
            return redirect(url_for('admin.grupos') + (f'#grupo-{grupo_id}' if grupo_id else ''))
    with e.banco.conexao() as conn:
        lista = grupos.listar(conn)
        equipe = atendimento.tecnicos(conn)
    return render_template('admin_grupos.html', grupos=lista, equipe=equipe, valores=valores,
                           nomes={t['login']: t['nome'] for t in equipe})
