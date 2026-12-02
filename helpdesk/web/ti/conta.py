"""Minha conta (TI): senha, app autenticador (TOTP), códigos de recuperação, sessões abertas e a confirmação de
identidade (reautenticação) pedida antes das ações sensíveis."""
from flask import abort, flash, redirect, render_template, request, url_for

from ...seguranca import totp
from ...seguranca.permissoes import exige, pode, publica
from ...seguranca.reautenticacao import VALIDADE_MIN, exige_reautenticacao, reautenticado
from ...seguranca.sessao import (
    ator_atual,
    confirmar_mfa,
    destino_seguro,
    ext,
    ip,
    pendente_totp,
    sair,
    sessao_servidor,
    usuario_atual,
    usuario_ti,
)
from ...servicos import bloqueio, contas, dois_fatores, sessoes
from ...servicos.auditoria import Ator, auditar
from . import bp


def _inicio(u):
    return url_for('ti.chamados') if pode(u, 'chamado.ver') else url_for('publico.inicio')


@bp.route('/admin/minha-senha', methods=['GET', 'POST'])
@exige('conta.propria')
def minha_senha():
    """Minha conta: trocar a senha, app autenticador, códigos de recuperação e sessões abertas."""
    e = ext()
    eu = usuario_atual()
    s = sessao_servidor()
    if request.method == 'POST':
        acao = request.form.get('acao', 'senha')
        try:
            with e.banco.conexao() as conn:
                if acao == 'senha':
                    if request.form.get('nova', '') != request.form.get('nova2', ''):
                        raise contas.Erro('A nova senha e a confirmação não conferem.')
                    u = contas.trocar_propria_senha(conn, ator_atual(), eu['login'], request.form.get('atual', ''),
                                                    request.form.get('nova', ''))
                    sessoes.atualizar_versao(conn, s['id'], u['versao'])  # esta continua; as outras caem
                    flash('Senha alterada. Os outros aparelhos em que você estava logado saíram.', 'ok')
                elif acao == 'encerrar':
                    sid = request.form.get('sessao', type=int)
                    if sid == s['id']:
                        raise contas.Erro('Para sair deste aparelho, use o botão Sair.')
                    ok = sessoes.encerrar(conn, ator_atual(), sid, 'encerrada', login=eu['login'])
                    flash('Sessão encerrada: aquele aparelho vai pedir login de novo.' if ok
                          else 'Essa sessão já tinha sido encerrada.', 'ok' if ok else 'erro')
                elif acao == 'encerrar_outras':
                    n = sessoes.encerrar_todas(conn, ator_atual(), eu['login'], 'encerrada', exceto=s['id'])
                    flash(f'{n} sessão(ões) encerrada(s). Só este aparelho continua logado.' if n
                          else 'Não havia outras sessões abertas.', 'ok')
                else:
                    abort(400)
        except contas.Erro as erro:
            flash(str(erro), 'erro')
        return redirect(url_for('ti.minha_senha'))
    with e.banco.conexao() as conn:
        lista = sessoes.ativas(conn, eu['login'], e.config.sessao_horas)
        tem_app = dois_fatores.ativo(conn, eu['login'])
        exigido = dois_fatores.exigido(conn, eu)
        restantes = dois_fatores.codigos_restantes(conn, eu['login']) if tem_app else 0
        conta = contas.obter(conn, eu['login'])
    return render_template('minha_senha.html', eu=conta, senha_min=contas.SENHA_MIN, sessoes=lista, sessao_id=s['id'],
                           tem_app=tem_app, app_exigido=exigido, codigos_restantes=restantes)


@bp.post('/conta/codigos-de-recuperacao')
@exige('conta.propria')
@exige_reautenticacao
def codigos_novos():
    eu = usuario_atual()
    try:
        with ext().banco.conexao() as conn:
            codigos = dois_fatores.gerar_novos_codigos(conn, ator_atual(), eu['login'])
    except dois_fatores.Erro as erro:
        flash(str(erro), 'erro')
        return redirect(url_for('ti.minha_senha'))
    return render_template('conta_codigos.html', codigos=codigos, proximo=url_for('ti.minha_senha'), novos=True)


@bp.post('/conta/app-autenticador/remover')
@exige('conta.propria')
@exige_reautenticacao
def remover_app():
    eu = usuario_atual()
    with ext().banco.conexao() as conn:
        if dois_fatores.exigido(conn, eu):
            flash('O app autenticador é obrigatório para o seu perfil. Para trocar de celular, use '
                  '“Trocar de celular”.', 'erro')
            return redirect(url_for('ti.minha_senha'))
        dois_fatores.desativar(conn, ator_atual(), eu['login'], 'removido pela própria pessoa')
    flash('App autenticador removido. Entre de novo (só com a senha).', 'ok')
    return redirect(url_for('ti.minha_senha'))  # a sessão caiu (versao): de lá vai para o login


@bp.route('/conta/app-autenticador', methods=['GET', 'POST'])
@publica  # a sessão que ainda deve o app não tem permissão nenhuma: a checagem é aqui dentro
def app_autenticador():
    """Cadastro do app autenticador (QR Code gerado no servidor, sem internet). Obrigatório no primeiro login do
    administrador; trocar de celular depois pede a confirmação de identidade."""
    e = ext()
    eu = usuario_ti()
    pendente = pendente_totp()
    if eu is None and pendente is None:
        return redirect(url_for('publico.login', proximo=request.full_path.rstrip('?')))
    conta = eu or pendente
    proximo = destino_seguro(request.values.get('proximo'), _inicio(conta) if eu else url_for('ti.chamados'))
    with e.banco.conexao() as conn:
        ja_tem = dois_fatores.ativo(conn, conta['login'])
    if pendente and ja_tem:
        # A conta já tem app (cadastrado em outro navegador): esta sessão, aberta só com a senha, não pode trocá-lo.
        sair()
        flash('Esta conta já tem app autenticador. Entre de novo com a senha e o código do app.', 'erro')
        return redirect(url_for('publico.login'))
    if eu and ja_tem and not reautenticado():  # trocar de celular: confirma quem é antes
        return redirect(url_for('ti.confirmar_identidade', proximo=request.full_path.rstrip('?')))
    erro = None
    if request.method == 'POST':
        try:
            with e.banco.conexao() as conn:
                codigos = dois_fatores.confirmar_cadastro(conn, ator_atual() if eu else
                                                          Ator(conta['login'], conta['perfil'], ip(), conta['nome']),
                                                          conta['login'], request.form.get('codigo', '')[:20])
                # confirmar_cadastro derrubou as outras sessões (versao); esta continua valendo
                sessoes.atualizar_versao(conn, sessao_servidor()['id'], contas.obter(conn, conta['login'])['versao'])
                if pendente:
                    contas.registrar_login(conn, conta, ip(), True)
        except dois_fatores.Erro as err:
            erro = str(err)
        else:
            confirmar_mfa()
            return render_template('conta_codigos.html', codigos=codigos, proximo=proximo, novos=False)
    with e.banco.conexao() as conn:
        segredo = (None if request.method == 'POST' or request.args.get('novo') else
                   dois_fatores.pendente(conn, conta['login'])) or dois_fatores.iniciar_cadastro(conn, conta['login'])
        if request.method == 'POST':  # errou o código: mostra o mesmo QR (não obriga a ler de novo)
            segredo = dois_fatores.pendente(conn, conta['login']) or segredo
    endereco = totp.uri(segredo, conta['login'])
    return render_template('conta_app.html', conta=conta, qr=totp.qr_svg_data_uri(endereco),
                           segredo=totp.agrupado(segredo), erro=erro, proximo=proximo, obrigatorio=bool(pendente),
                           trocando=ja_tem)


@bp.route('/conta/confirmar', methods=['GET', 'POST'])
@exige('conta.propria')
def confirmar_identidade():
    """Reautenticação: senha + código do app (se a conta tem), válida por alguns minutos nesta sessão."""
    e = ext()
    eu = usuario_atual()
    proximo = destino_seguro(request.values.get('proximo'), _inicio(eu))
    with e.banco.conexao() as conn:
        tem_app = dois_fatores.ativo(conn, eu['login'])
    erro = None
    if request.method == 'POST':
        with e.banco.conexao() as conn:
            espera = bloqueio.segundos_restantes(conn, bloqueio.chave_conta(eu['login']), bloqueio.chave_ip(ip()))
            if espera:
                erro = f'Muitas tentativas erradas. Espere {bloqueio.esperar_texto(espera)}.'
            else:
                senha_ok = contas.autenticar(conn, eu['login'], request.form.get('senha', '')[:300], ip()) is not None
                codigo_ok = senha_ok and (not tem_app or dois_fatores.verificar(
                    conn, ator_atual(), eu['login'], request.form.get('codigo', '')[:20]))
                if senha_ok and codigo_ok:
                    sessoes.marcar_reautenticacao(conn, sessao_servidor()['id'], VALIDADE_MIN)
                    auditar(conn, ator_atual(), 'seguranca.reautenticar', 'usuario', eu['login'])
                else:
                    if senha_ok:  # senha certa, código errado (a falha da senha já foi auditada)
                        contas.registrar_falha_login(conn, eu['login'], ip(), 'reautenticacao')
                    bloqueio.registrar_falha(conn, bloqueio.chave_conta(eu['login']))
                    bloqueio.registrar_falha(conn, bloqueio.chave_ip(ip()))
                    erro = ('Senha ou código não conferem.' if tem_app else 'Senha incorreta.')
        if not erro:
            flash(f'Identidade confirmada por {VALIDADE_MIN} minutos.', 'ok')
            return redirect(proximo)
    return render_template('conta_confirmar.html', erro=erro, proximo=proximo, tem_app=tem_app,
                           validade=VALIDADE_MIN)
