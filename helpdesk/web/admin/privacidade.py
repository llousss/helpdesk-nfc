"""Privacidade (LGPD, fase 04): retenção automática, exportação e anonimização dos dados de uma pessoa.

Tudo o que é POST aqui pede a confirmação de identidade (senha + código do app): consultar/exportar dados pessoais,
anonimizar e mudar a retenção. O e-mail da pessoa vai sempre no corpo do POST, nunca na URL.
"""
from datetime import datetime

from flask import Response, flash, redirect, render_template, request, url_for

from ...seguranca.permissoes import exige
from ...seguranca.reautenticacao import reautenticado
from ...seguranca.sessao import ator_atual, ext
from ...servicos import configuracoes as cfg
from ...servicos import privacidade as svc
from . import bp

ACOES = ('resumo', 'exportar', 'anonimizar', 'retencao')


@bp.route('/admin/privacidade', methods=['GET', 'POST'])
@exige('lgpd.gerenciar')
def privacidade():
    e = ext()
    resultado = None
    if request.method == 'POST':
        acao = request.form.get('acao', '')
        if acao not in ACOES:
            flash('Escolha o que fazer.', 'erro')
            return redirect(url_for('admin.privacidade'))
        if not reautenticado():
            flash('Por segurança, confirme sua senha e o código do app autenticador e repita a ação.', 'erro')
            ancora = 'retencao' if acao == 'retencao' else 'pessoa'
            return redirect(url_for('ti.confirmar_identidade', proximo=url_for('admin.privacidade') + '#' + ancora))
        email, motivo = request.form.get('email', ''), request.form.get('motivo', '')
        try:
            with e.banco.conexao() as conn:
                if acao == 'retencao':
                    cfg.salvar_retencao(conn, ator_atual(), request.form.get('meses'))
                    meses = cfg.obter(conn, 'retencao')['meses']
                elif acao == 'resumo':
                    dados = svc.dados_da_pessoa(conn, email)
                    resultado = {'email': dados['email'], **svc.contagem(dados)}
                elif acao == 'exportar':
                    conteudo, dados = svc.exportar(conn, ator_atual(), email, motivo)
                else:
                    n = svc.anonimizar(conn, ator_atual(), email, motivo, request.form.get('confirmacao'))
        except (svc.Erro, cfg.Erro) as erro:
            flash(str(erro), 'erro')
            return redirect(url_for('admin.privacidade') + ('#retencao' if acao == 'retencao' else '#pessoa'))
        if acao == 'retencao':
            flash(f'Retenção salva: chamados encerrados há mais de {meses} meses são anonimizados uma vez por dia.'
                  if meses else 'Retenção desligada: nenhum chamado será anonimizado automaticamente.', 'ok')
            return redirect(url_for('admin.privacidade') + '#retencao')
        if acao == 'exportar':
            nome = f'dados-pessoais-{datetime.now():%Y%m%d-%H%M}.json'
            return Response(conteudo, mimetype='application/json',
                            headers={'Content-Disposition': f'attachment; filename="{nome}"'})
        if acao == 'anonimizar':
            flash(f'Dados anonimizados: {n["chamados"]} chamado(s), {n["mais_um"]} “+1”, {n["mensagens"]} '
                  f'mensagem(ns){" e a conta do portal" if n["conta"] else ""}. O registro do pedido ficou na '
                  'auditoria (sem o e-mail).', 'ok')
            return redirect(url_for('admin.privacidade'))
    with e.banco.conexao() as conn:
        meses = cfg.obter(conn, 'retencao')['meses']
        pendentes = svc.pendentes_retencao(conn, meses)
    return render_template('admin_privacidade.html', meses=meses, pendentes=pendentes, resultado=resultado,
                           reautenticado=reautenticado(), CONFIRMACAO=svc.CONFIRMACAO_ANONIMIZAR,
                           MAX_MESES=cfg.RETENCAO_MAX_MESES)
