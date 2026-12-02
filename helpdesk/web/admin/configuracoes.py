"""Configurações do TI (fases 03/04), com histórico de versões e restauração, e regras de automação.

Seções sensíveis (endereço das etiquetas, segurança, retenção) pedem a confirmação de identidade (senha + código)
para salvar e para restaurar. Os valores que vivem em memória (categorias, textos dos e-mails, domínios, endereço
das etiquetas) são postos em uso a cada gravação e conferidos a cada 10 s (outra instância no mesmo banco, linha
de comando) por `config_em_dia`.
"""
import json
import sqlite3
import time

from flask import flash, redirect, render_template, request, url_for

from ...seguranca.permissoes import exige
from ...seguranca.reautenticacao import reautenticado
from ...seguranca.sessao import ator_atual, ext
from ...servicos import configuracoes as cfg
from . import bp

CHECAGEM_S = 10
TEXTOS_OK = {'expediente': 'Horário comercial salvo: os prazos de SLA passam a contar assim.',
             'conclusao': 'Regras para concluir salvas.', 'causas': 'Lista de causas salva.',
             'feriado': 'Feriado incluído: o SLA não conta esse dia.', 'feriado_remover': 'Feriado removido.',
             'politica': 'Prazo salvo.', 'politica_remover': 'Prazo específico removido.',
             'categorias': 'Categorias salvas: já valem no “Abrir chamado”.',
             'textos_email': 'Textos dos e-mails salvos: valem para os próximos e-mails.',
             'dominios': 'Domínios de e-mail salvos.',
             'etiquetas': 'Endereço das etiquetas salvo. Os QR Codes novos já saem com ele; reimprima as etiquetas.',
             'seguranca': 'Segurança salva.',
             'custos': 'Custos salvos: o relatório Inventário e custo já usa os valores novos.'}
SECAO_DO_FORM = {'feriado': 'feriados', 'feriado_remover': 'feriados', 'politica': 'sla', 'politica_remover': 'sla'}


@bp.before_app_request
def config_em_dia():
    """Põe em uso o que mudou nas Configurações (1ª requisição do app e, depois, no máximo a cada CHECAGEM_S)."""
    if request.endpoint == 'static':
        return
    e = ext()
    agora_s = time.monotonic()
    if getattr(e, 'config_versao', None) is not None and agora_s - getattr(e, 'config_checada', 0) < CHECAGEM_S:
        return
    e.config_checada = agora_s
    try:
        with e.banco.conexao() as conn:
            if getattr(e, 'config_versao', None) is None or cfg.mudou_desde(conn, e.config_versao):
                cfg.aplicar(conn, e)
    except sqlite3.OperationalError:  # banco ainda sem a migração 0011 (comando sem migrar)
        pass


def _confirmar(ancora):
    flash('Por segurança, confirme sua senha e o código do app autenticador e salve de novo.', 'erro')
    return redirect(url_for('ti.confirmar_identidade', proximo=url_for('admin.configuracoes') + '#' + ancora))


def _salvar(conn, ator, secao, form):
    if secao == 'expediente':
        cfg.salvar_expediente(conn, ator, form)
    elif secao == 'conclusao':
        cfg.salvar_conclusao(conn, ator, form.get('solucao_obrigatoria') == '1', form.get('causa_obrigatoria') == '1')
    elif secao == 'causas':
        cfg.salvar_causas(conn, ator, form.get('causas'))
    elif secao == 'feriado':
        cfg.adicionar_feriado(conn, ator, form.get('data'), form.get('nome'))
    elif secao == 'feriado_remover':
        cfg.remover_feriado(conn, ator, form.get('data', ''))
    elif secao == 'politica':
        cfg.salvar_politica(conn, ator, form.get('prioridade'), form.get('categoria'), form.get('resposta'),
                            form.get('resolucao'))
    elif secao == 'politica_remover':
        cfg.remover_politica(conn, ator, form.get('politica_id', type=int))
    elif secao == 'categorias':
        cfg.salvar_categorias(conn, ator, form)
    elif secao == 'textos_email':
        cfg.salvar_textos_email(conn, ator, form)
    elif secao == 'dominios':
        cfg.salvar_dominios(conn, ator, form.get('dominios'), usar_env=form.get('usar_env') == '1')
    elif secao == 'etiquetas':
        cfg.salvar_etiquetas(conn, ator, form.get('url'), form.get('confirmacao'), usar_env=form.get('usar_env') == '1')
    elif secao == 'seguranca':
        cfg.salvar_seguranca(conn, ator, form.get('totp_tecnico_obrigatorio') == '1')
    elif secao == 'custos':
        cfg.salvar_custos(conn, ator, form)


@bp.route('/admin/configuracoes', methods=['GET', 'POST'])
@exige('config.gerenciar')
def configuracoes():
    """Uma tela com seções (âncoras): atendimento (SLA, horário, feriados, conclusão), categorias, e-mails,
    etiquetas e segurança. Cada seção tem histórico de versões."""
    from ...db.repositorios import console as repo_console
    from ...servicos import categorias, notificacoes
    from ...servicos.sla import NOMES_PRIORIDADE
    e = ext()
    if request.method == 'POST':
        secao = request.form.get('secao', '')
        if secao not in TEXTOS_OK:
            flash('Escolha o que salvar.', 'erro')
            return redirect(url_for('admin.configuracoes'))
        ancora = SECAO_DO_FORM.get(secao, secao)
        if ancora in cfg.SENSIVEIS and not reautenticado():
            return _confirmar(ancora)
        try:
            with e.banco.conexao() as conn:
                _salvar(conn, ator_atual(), secao, request.form)
                cfg.aplicar(conn, e)
        except cfg.Erro as erro:
            flash(str(erro), 'erro')
        else:
            flash(TEXTOS_OK[secao], 'ok')
        return redirect(url_for('admin.configuracoes') + '#' + ancora)
    with e.banco.conexao() as conn:
        dados = {'expediente': cfg.obter(conn, 'expediente'), 'conclusao': cfg.obter(conn, 'conclusao'),
                 'causas': cfg.obter(conn, 'causas'), 'feriados': repo_console.feriados(conn),
                 'politicas': repo_console.politicas(conn), 'dominios': cfg.obter(conn, 'dominios')['dominios'],
                 'etiquetas': cfg.obter(conn, 'etiquetas')['url'], 'seguranca': cfg.obter(conn, 'seguranca'),
                 'retencao': cfg.obter(conn, 'retencao')['meses'], 'custos': cfg.obter(conn, 'custos')}
    env = getattr(e, 'config_env', e.config)
    return render_template('admin_configuracoes.html', d=dados, DIAS=cfg.DIAS, NOMES_PRIORIDADE=NOMES_PRIORIDADE,
                           CATEGORIAS=categorias.lista(), CATEGORIAS_TODAS=categorias.lista(incluir_inativas=True),
                           FABRICA=categorias.PADROES, ICONES=categorias.ICONES, em_texto=cfg.em_texto,
                           TEXTOS=notificacoes.textos_atuais(), MARCADORES=notificacoes.MARCADORES,
                           env_dominios=env.email_dominios_ordem, env_url=env.url_etiquetas,
                           url_atual=e.config.url_etiquetas, CONFIRMACAO=cfg.CONFIRMACAO_ETIQUETAS,
                           SECOES=cfg.SECOES, reautenticado=reautenticado(), em_reais=cfg.centavos_para_reais)


@bp.route('/admin/configuracoes/historico', methods=['GET', 'POST'])
@exige('config.gerenciar')
def config_historico():
    """Versões de uma seção (?secao=) e "restaurar esta versão" (POST versao_id)."""
    e = ext()
    secao = request.values.get('secao', '')
    if secao not in cfg.SECOES:
        secao = 'sla'
    if request.method == 'POST':
        volta = url_for('admin.config_historico', secao=secao)
        if secao in cfg.SENSIVEIS and not reautenticado():
            flash('Por segurança, confirme sua senha e o código do app autenticador e restaure de novo.', 'erro')
            return redirect(url_for('ti.confirmar_identidade', proximo=volta))
        try:
            with e.banco.conexao() as conn:
                v = cfg.repo_v.obter(conn, request.form.get('versao_id', type=int))
                if v is None or v['secao'] != secao:
                    raise cfg.Erro('Versão não encontrada.')
                cfg.restaurar(conn, ator_atual(), v['id'])
                cfg.aplicar(conn, e)
        except cfg.Erro as erro:
            flash(str(erro), 'erro')
        else:
            flash(f'Versão #{v["id"]} restaurada: {cfg.SECOES[secao]} voltou a ficar como estava nela.', 'ok')
        return redirect(volta)
    with e.banco.conexao() as conn:
        versoes = cfg.historico(conn, secao)
        atual = cfg.ler_secao(conn, secao)
    vigente = next((v['id'] for v in versoes if v['valor'] == atual), None)
    for v in versoes:
        v['texto'] = json.dumps(v['valor'], ensure_ascii=False, indent=2, sort_keys=True)
    return render_template('admin_config_historico.html', secao=secao, SECOES=cfg.SECOES, versoes=versoes,
                           vigente=vigente, sensivel=secao in cfg.SENSIVEIS)


@bp.route('/admin/regras', methods=['GET', 'POST'])
@exige('config.gerenciar')
def regras():
    """Regras de automação (atribuir, prioridade, seguidor) com condições simples."""
    from ...db.repositorios import console as repo_console
    from ...servicos import atendimento, automacao, categorias
    from ...servicos.equipamentos import TIPOS
    from ...servicos.sla import NOMES_PRIORIDADE
    e = ext()
    with e.banco.conexao() as conn:
        equipe = atendimento.tecnicos(conn)
        logins = [t['login'] for t in equipe]
        if request.method == 'POST':
            try:
                automacao.salvar(conn, ator_atual(), request.form.get('regra_id', type=int), request.form, logins)
            except automacao.Erro as erro:
                flash(str(erro), 'erro')
            else:
                flash('Regra salva. Ela vale para os próximos chamados (e para os abertos quando receberem +1).', 'ok')
                return redirect(url_for('admin.regras'))
        lista = repo_console.regras(conn)
        nomes = {t['login']: t['nome'] for t in equipe}
        for r in lista:
            r['descricao'] = automacao.descrever(r, nomes)
            r['vezes'] = conn.execute('SELECT COUNT(*) FROM regra_execucoes WHERE regra_id = ?', (r['id'],)).fetchone()[0]
    return render_template('admin_regras.html', regras=lista, equipe=equipe, CATEGORIAS=categorias.lista(),
                           TIPOS=TIPOS, NOMES_PRIORIDADE=NOMES_PRIORIDADE, ORIGENS=automacao.ORIGENS,
                           valores=request.form if request.method == 'POST' else {})


@bp.post('/admin/regras/<int:regra_id>/estado')
@exige('config.gerenciar')
def regra_estado(regra_id):
    from ...servicos import automacao
    acao = request.form.get('acao')
    with ext().banco.conexao() as conn:
        if acao == 'excluir':
            ok = automacao.excluir(conn, ator_atual(), regra_id)
            texto = 'Regra apagada (o histórico dos chamados continua).'
        else:
            ok = automacao.ativar(conn, ator_atual(), regra_id, acao == 'ativar')
            texto = 'Regra ligada.' if acao == 'ativar' else 'Regra desligada.'
    flash(texto if ok else 'Regra não encontrada.', 'ok' if ok else 'erro')
    return redirect(url_for('admin.regras'))
