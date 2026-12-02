"""Tela Equipe: contas do TI — convite por e-mail, perfis, ativar/desativar (com transferência dos chamados abertos),
senha, app autenticador, sessões abertas de cada pessoa e desbloqueio de login.

Criar conta, convidar/reenviar convite, mudar perfil, redefinir a senha ou o app autenticador de outra pessoa pedem a
confirmação de identidade (senha + código): cada uma dessas dá acesso a uma conta do TI."""
from flask import abort, current_app, flash, redirect, render_template, request, url_for

from ...seguranca.permissoes import exige
from ...seguranca.reautenticacao import reautenticado
from ...seguranca.sessao import ator_atual, ext, sessao_servidor, usuario_atual
from ...servicos import atendimento, bloqueio, contas, dois_fatores, notificacoes, sessoes
from . import bp

SENSIVEIS = ('perfil', 'redefinir_app', 'criar', 'convidar', 'reenviar')  # + 'senha' de outra pessoa


def _link_convite(token):
    return f'{ext().config.url_etiquetas}{url_for("publico.convite", token=token)}'


def _acao_equipe(conn, ator, eu, acao, login_alvo, form):
    """Executa uma ação da tela Equipe; devolve (mensagem, link do convite ou None). contas.Erro vai para a tela."""
    if acao == 'convidar':
        u, token = contas.convidar(conn, ator, login_alvo, form.get('nome', ''), form.get('perfil', 'tecnico'),
                                   form.get('email', ''))
        return f'Convite criado para {u["nome"]} ({u["login"]}).', (u, token)
    if acao == 'reenviar':
        u, token = contas.reenviar_convite(conn, ator, login_alvo)
        return f'Convite de {u["login"]} reenviado (o link anterior deixou de valer).', (u, token)
    if acao == 'criar':
        if form.get('senha', '') != form.get('senha2', ''):
            raise contas.Erro('As senhas não conferem.')
        u = contas.criar(conn, ator, login_alvo, form.get('nome', ''), form.get('perfil', 'tecnico'),
                         form.get('senha', ''), form.get('email', ''))
        return (f'{u["nome"]} ({u["login"]}) cadastrado como {contas.NOMES_PERFIL[u["perfil"]].lower()}. '
                'Passe o login e a senha para a pessoa.'), None
    if acao == 'senha':
        if form.get('senha', '') != form.get('senha2', ''):
            raise contas.Erro('As senhas não conferem.')
        u = contas.alterar(conn, ator, login_alvo, senha=form.get('senha', ''))
        if u['login'] == eu['login']:
            sessoes.atualizar_versao(conn, sessao_servidor()['id'], u['versao'])  # continua aqui; outros saem
            return 'Sua senha foi trocada. Outros aparelhos em que você estava logado saíram.', None
        return f'Senha de {u["login"]} redefinida. As sessões abertas dele foram encerradas.', None
    if acao == 'ativar':
        u = contas.alterar(conn, ator, login_alvo, ativo=True)
        return f'{u["login"]} reativado.', None
    if acao == 'desativar':
        if login_alvo == eu['login']:
            raise contas.Erro('Você não pode desativar o próprio usuário.')
        destino = form.get('transferir_para') or None
        if destino:
            alvo = contas.obter(conn, destino)
            if alvo is None or not alvo['ativo'] or destino == login_alvo:
                raise contas.Erro('Escolha uma pessoa ativa para receber os chamados.')
        u = contas.alterar(conn, ator, login_alvo, ativo=False)
        ids = contas.transferir_chamados(conn, ator, u['login'], destino)
        resto = (f' {len(ids)} chamado(s) aberto(s) passaram para {destino}.' if ids and destino else
                 f' {len(ids)} chamado(s) aberto(s) ficaram sem responsável.' if ids else '')
        return f'{u["login"]} desativado: não entra mais na área do TI.{resto}', None
    if acao == 'perfil':
        if login_alvo == eu['login']:
            raise contas.Erro('Peça a outro administrador para mudar o seu perfil.')
        u = contas.alterar(conn, ator, login_alvo, perfil=form.get('perfil', ''))
        return f'{u["login"]} agora é {contas.NOMES_PERFIL[u["perfil"]].lower()}.', None
    if acao == 'dados':
        u = contas.alterar(conn, ator, login_alvo, nome=form.get('nome', ''), email=form.get('email', ''))
        return f'Dados de {u["login"]} atualizados.', None
    if acao == 'nome':  # compatibilidade com a tela antiga
        u = contas.alterar(conn, ator, login_alvo, nome=form.get('nome', ''))
        return f'Nome de {u["login"]} atualizado.', None
    if acao == 'redefinir_app':
        if login_alvo == eu['login']:
            raise contas.Erro('Para trocar o seu celular, use Minha conta.')
        motivo = ' '.join(form.get('motivo', '').split())[:200]
        if len(motivo) < 5:
            raise contas.Erro('Diga o motivo (ex.: perdeu o celular). Ele vai para a auditoria.')
        if not dois_fatores.desativar(conn, ator, login_alvo, motivo):
            raise contas.Erro('Essa pessoa não tem app autenticador cadastrado.')
        return (f'App autenticador de {login_alvo} redefinido: as sessões dele caíram e no próximo login ele cadastra '
                'o app de novo (obrigatório para administrador).'), None
    if acao == 'encerrar_sessao':
        ok = sessoes.encerrar(conn, ator, request.form.get('sessao', type=int), 'encerrada', login=login_alvo)
        return ('Sessão encerrada.' if ok else 'Essa sessão já tinha sido encerrada.'), None
    if acao == 'encerrar_todas':
        atual = sessao_servidor()['id'] if login_alvo == eu['login'] else None
        n = sessoes.encerrar_todas(conn, ator, login_alvo, 'encerrada', exceto=atual)
        return f'{n} sessão(ões) de {login_alvo} encerrada(s).', None
    if acao == 'desbloquear':
        bloqueio.liberar_conta(conn, ator, login_alvo)
        return f'Login de {login_alvo} desbloqueado.', None
    if acao == 'remover':
        if login_alvo == eu['login']:
            raise contas.Erro('Você não pode remover o próprio usuário.')
        contas.remover(conn, ator, login_alvo)
        return f'{login_alvo} removido. O nome dele continua no histórico dos chamados que atendeu.', None
    abort(400)


@bp.route('/admin/equipe', methods=['GET', 'POST'])
@exige('equipe.gerenciar')
def equipe():
    e = ext()
    eu = usuario_atual()
    valores, convite = {}, None
    if request.method == 'POST':
        acao = request.form.get('acao', '')
        login_alvo = request.form.get('login', '')
        sensivel = acao in SENSIVEIS or (acao == 'senha' and login_alvo != eu['login'])
        if sensivel and not reautenticado():
            flash('Por segurança, confirme sua senha e o código do app e repita a ação.', 'erro')
            return redirect(url_for('ti.confirmar_identidade', proximo=url_for('admin.equipe')))
        if acao in ('criar', 'convidar'):
            valores = {'login': login_alvo, 'nome': request.form.get('nome', ''), 'email': request.form.get('email', ''),
                       'perfil': request.form.get('perfil', 'tecnico'), 'modo': acao}
        try:
            with e.banco.conexao() as conn:
                mensagem, convite = _acao_equipe(conn, ator_atual(), eu, acao, login_alvo, request.form)
        except contas.Erro as erro:
            flash(str(erro), 'erro')
            if acao not in ('criar', 'convidar'):
                return redirect(url_for('admin.equipe'))
        else:
            flash(mensagem, 'ok')
            if not convite:
                return redirect(url_for('admin.equipe'))
            u, token = convite
            link = _link_convite(token)
            e.correio.enviar([notificacoes.convite_equipe(u, link, contas.CONVITE_HORAS)])
            # O link aparece só nesta resposta (não fica salvo): serve quando o e-mail está desligado (teste).
            convite = {'login': u['login'], 'email': u['email'], 'link': link,
                       'enviado': e.config.email_modo == 'smtp' and e.correio.permitido(u['email'])}
            valores = {}
    horas = e.config.sessao_horas
    with e.banco.conexao() as conn:
        usuarios = contas.listar(conn)
        contagem = sessoes.contar_ativas(conn, horas)
        abertas = {u['login']: sessoes.ativas(conn, u['login'], horas) for u in usuarios if contagem.get(u['login'])}
        com_app = {u['login'] for u in usuarios if dois_fatores.ativo(conn, u['login'])}
        bloqueados = {u['login'] for u in usuarios
                      if bloqueio.segundos_restantes(conn, bloqueio.chave_conta(u['login']))}
        chamados = contas.abertos_por_responsavel(conn)
        equipe_ativa = atendimento.tecnicos(conn)
    return render_template('equipe.html', usuarios=usuarios, eu=eu, valores=valores, senha_min=contas.SENHA_MIN,
                           abrir_cadastro=bool(valores), convite=convite, sessoes_abertas=abertas,
                           contagem_sessoes=contagem, com_app=com_app, bloqueados=bloqueados, abertos=chamados,
                           equipe_ativa=equipe_ativa, sessao_atual=sessao_servidor()['id'],
                           tem_grupos='admin.grupos' in current_app.view_functions,
                           convite_horas=contas.CONVITE_HORAS)
