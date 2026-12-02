"""Saúde do sistema: banco, uploads, backups, erros recentes, tarefas em segundo plano e versão publicada."""
import json
import logging

from flask import flash, redirect, render_template, request, url_for

from ...seguranca.permissoes import exige
from ...seguranca.sessao import ator_atual, ext
from ...servicos import backup
from ...servicos import saude as svc
from . import bp


@bp.route('/admin/saude')
@exige('sistema.saude')
def saude():
    e = ext()
    with e.banco.conexao() as conn:
        dados = svc.coletar(conn, e.config)
    return render_template('admin_saude.html', s=dados)


@bp.post('/admin/saude/backup')
@exige('sistema.saude')
def saude_backup():
    e = ext()
    try:
        r = backup.fazer(e.config, e.banco, ator_atual())
    except Exception:  # noqa: BLE001 (a falha vai para o log e para os erros recentes da própria tela)
        logging.getLogger(__name__).exception('Backup manual falhou')
        flash('O backup falhou. Veja “Erros recentes” abaixo e a pasta de backups.', 'erro')
    else:
        flash(f'Backup feito: {r["arquivo"]}. Uploads: {r["uploads_copiados"]} arquivo(s) novo(s) copiado(s).', 'ok')
    return redirect(url_for('admin.saude'))


@bp.post('/admin/saude/notificacoes')
@exige('sistema.saude')
def saude_notificacoes():
    """Fila de notificações (fase 07): enviar agora, tentar de novo uma desistida ou descartá-la."""
    from ...db.repositorios import notificacoes as repo_notif
    from ...servicos import central
    from ...servicos.auditoria import auditar
    e = ext()
    acao = request.form.get('acao')
    if acao == 'processar':
        n = central.processar(e, forcar=True)
        flash(f'{n} notificação(ões) saíram da fila.', 'ok')
    elif acao in ('reenviar', 'cancelar'):
        nid = request.form.get('id', type=int)
        with e.banco.conexao() as conn:
            n = repo_notif.obter(conn, nid)
            if acao == 'reenviar' and n and any(p.get('evento') in central.COM_SEGREDO
                                                for p in json.loads(n['partes'])):
                flash('Código de acesso e convite não são reenviados (o texto foi apagado e já venceu): '
                      'peça para a pessoa pedir um novo.', 'erro')
                return redirect(url_for('admin.saude', _anchor='notificacoes'))
            feito = (repo_notif.reenviar if acao == 'reenviar' else repo_notif.cancelar)(conn, nid)
            if feito:
                auditar(conn, ator_atual(), f'notificacao.{acao}', 'notificacao', nid)
        if feito and acao == 'reenviar':
            e.correio.acordar.set()
        if not feito:
            flash('Essa notificação já saiu ou não existe mais.', 'erro')
        else:
            flash('Pronto: voltou para a fila.' if acao == 'reenviar' else 'Notificação descartada.', 'ok')
    return redirect(url_for('admin.saude', _anchor='notificacoes'))
