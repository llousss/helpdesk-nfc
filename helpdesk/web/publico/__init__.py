"""Rotas públicas (rede local, sem login): página inicial, Abrir chamado (3 passos), etiqueta /e/<código>, +1 e login do TI.

As URLs são contrato: /e/<código> está impresso nos QR Codes e gravado nas tags NFC.
"""
import logging

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

from ...db.repositorios import chamados as repo_chamados
from ...db.repositorios import conhecimento as repo_kb
from ...db.repositorios import equipamentos as repo_eq
from ...db.repositorios import portal as repo_portal
from ...seguranca.csrf import iguais, isento_csrf
from ...seguranca.permissoes import exige, publica
from ...seguranca.sessao import (
    colaborador_atual,
    destino_seguro,
    entrar,
    ext,
    guardar_pre_login,
    ip,
    lembrar_chamado,
    pre_login,
    sair,
)
from ...servicos import anexos, bloqueio, categorias, conhecimento, contas, dois_fatores, notificacoes, portal, sessoes
from ...servicos import chamados as svc
from ...servicos import equipamentos as eqs
from ...servicos.auditoria import Ator

log = logging.getLogger('helpdesk')
bp = Blueprint('publico', __name__)


@bp.route('/')
@publica
def inicio():
    """Portal: avisos do TI, busca na Ajuda, Abrir chamado e Meus chamados."""
    p = colaborador_atual()
    with ext().banco.conexao() as conn:
        populares = sorted(conhecimento.buscar(conn), key=lambda a: -a['ajudou'])[:4]
        resumo = None
        if p and p['confirmado']:
            ativos, _ = portal.meus_chamados(conn, p['email'])
            resumo = {'ativos': len(ativos),
                      'voce': sum(1 for c in ativos if c['situacao']['chave'] in ('voce', 'confirme')),
                      'novidades': sum(1 for c in ativos if c['novidade'])}
    return render_template('portal_inicio.html', populares=populares, resumo=resumo)


def _tela_abrir(conn, p, etiqueta, valores, erros=(), status=200):
    eq_etiqueta = repo_eq.obter(conn, etiqueta) if etiqueta else None
    sugeridos = repo_portal.equipamentos_sugeridos(
        conn, None, (p or {}).get('setor'), (p or {}).get('nome'),
        eq_etiqueta['codigo'] if eq_etiqueta and eq_etiqueta['ativo'] else None, limite=30)
    tipos = {k: list(v[2]) if v[2] is not None else None for k, v in categorias.CATEGORIAS.items()}
    return render_template('portal_abrir.html', p=p, etiqueta=etiqueta, eq_etiqueta=eq_etiqueta, valores=valores,
                           erros=list(erros), sugeridos=sugeridos, categorias=categorias.lista(),
                           tipos_por_categoria=tipos, max_anexos=anexos.MAX_POR_ENVIO), status


@bp.route('/abrir-chamado', methods=('GET', 'POST'))
@exige('chamado.abrir')
@isento_csrf
def abrir_chamado():
    """Abrir chamado em 3 passos: categoria -> equipamento -> detalhes e anexos.
    Sem login (nome e e-mail lembrados no navegador) ou com login (a conta preenche nome e e-mail)."""
    e = ext()
    p = colaborador_atual()
    etiqueta = repo_eq.normalizar_codigo(request.values.get('etiqueta'))
    etiqueta = etiqueta if eqs.codigo_valido(etiqueta) else ''
    if request.method == 'GET':
        valores = {'categoria': request.args.get('categoria', '')}
        with e.banco.conexao() as conn:
            if etiqueta:
                eq = repo_eq.obter(conn, etiqueta)
                if eq and eq['ativo']:
                    valores.update(categoria=categorias.da_etiqueta(eq['tipo']), equipamento=eq['codigo'])
            return _tela_abrir(conn, p, etiqueta, valores)

    if p and not iguais(request.form.get('_csrf', ''), session.get('_csrf', '')):
        abort(400, 'A página expirou. Volte, recarregue e tente de novo.')  # logado: o formulário age em nome da conta
    if p:
        nome, email = p['nome'], p['email']
        _, _, descricao = svc.ler_formulario(request.form)
    else:
        nome, email, descricao = svc.ler_formulario(request.form)
    categoria = request.form.get('categoria') or None
    categoria = categoria if categoria in categorias.CATEGORIAS else None
    cod_equip = request.form.get('equipamento') or ''
    if cod_equip == '_outro':  # "Outro: tenho o código da etiqueta"
        cod_equip = request.form.get('equipamento_outro') or ''
    cod_equip = repo_eq.normalizar_codigo(cod_equip)
    valores = dict(request.form)
    with e.banco.conexao() as conn:
        eq = repo_eq.obter(conn, cod_equip) if cod_equip else None
        erros = []
        erro = svc.validar_formulario(nome, email, descricao)
        if erro:
            erros.append('Conte o que aconteceu (passo 3).' if p else erro)
        if cod_equip and not (eq and eq['ativo']):
            erros.append(f'Não achei o equipamento {cod_equip}. Confira o código na etiqueta ou escolha '
                         '"Não sei / não é um equipamento".')
        status = 400
        if not erros and p:
            try:
                portal.limite_da_conta(conn, p['email'])
            except portal.Erro as x:
                erros, status = [str(x)], 429
        if erros:
            return _tela_abrir(conn, p, etiqueta, valores, erros, status)
    salvos, erros = anexos.salvar_lote(request.files.getlist('anexos[]'), e.config.upload_folder)
    status = 400
    if erros:
        erros.append('Escolha os arquivos de novo antes de enviar.')
    elif not e.limitador.permitir(('novo', ip()), 6, 600):  # só conta o envio que ia mesmo abrir chamado
        anexos.apagar_arquivos(e.config.upload_folder, salvos)
        erros, status = ['Muitos chamados abertos deste computador em pouco tempo. Espere alguns minutos.'], 429
    if erros:
        with e.banco.conexao() as conn:
            return _tela_abrir(conn, p, etiqueta, valores, erros, status)
    imagens, videos, originais = anexos.separar(salvos)
    try:
        with e.banco.conexao() as conn:
            novo_id, mensagens = svc.abrir_pelo_formulario(conn, e.correio, nome, email, descricao, etiqueta, imagens,
                                                           videos, categoria, eq if eq and eq['ativo'] else None,
                                                           originais, 'portal' if p else 'formulario')
            if p:
                repo_portal.marcar_visto(conn, novo_id, p['email'])
    except Exception:
        anexos.apagar_arquivos(e.config.upload_folder, salvos)
        raise
    e.correio.enviar(mensagens)
    lembrar_chamado(novo_id)
    if p:
        flash(f'Chamado #{novo_id} aberto. O TI já foi avisado; acompanhe e converse por aqui.', 'ok')
        return redirect(url_for('colaborador.chamado', chamado_id=novo_id))
    return redirect(url_for('publico.sucesso', n=novo_id))


@bp.route('/sucesso')
@publica
def sucesso():
    """Página de agradecimento (o número só aparece para quem abriu, neste navegador)."""
    n = request.args.get('n', type=int)
    return render_template('success.html', numero=n if n in session.get('meus_chamados', []) else None)


# ---------------------------------------------------------------- página da etiqueta (QR / NFC)

def _pagina_etiqueta(conn, eq, erros=(), valores=None, status=200, foco=None):
    abertos = repo_chamados.abertos_do_equipamento(conn, eq['codigo'])
    arq = request.files.get('foto') if request.method == 'POST' else None
    if arq and arq.filename and erros:
        erros = list(erros) + ['A foto não foi guardada: escolha a foto de novo antes de enviar.']
    return render_template('etiqueta.html', eq=eq, abertos=abertos, problemas=eqs.problemas_do(eq['tipo']),
                           erros=list(erros), valores=valores or {}, foco=foco,
                           incidentes=repo_kb.avisos_do_equipamento(conn, eq['codigo'])), status


def _equipamento_ativo(conn, codigo):
    eq = repo_eq.obter(conn, codigo)
    return eq if eq and eq['ativo'] else None


@bp.get('/e/<codigo>')
@exige('chamado.abrir')
def etiqueta(codigo):
    cod = repo_eq.normalizar_codigo(codigo)
    with ext().banco.conexao() as conn:
        eq = repo_eq.obter(conn, cod)
        if not eq or not eq['ativo']:
            return render_template('etiqueta_nao_cadastrada.html', codigo=cod if eqs.codigo_valido(cod) else '',
                                   desativado=bool(eq)), 404
        if codigo != eq['codigo']:
            return redirect(url_for('publico.etiqueta', codigo=eq['codigo']))
        return _pagina_etiqueta(conn, eq)


@bp.post('/e/<codigo>/chamado')
@exige('chamado.abrir')
@isento_csrf
def etiqueta_abrir(codigo):
    e = ext()
    with e.banco.conexao() as conn:
        eq = _equipamento_ativo(conn, codigo) or abort(404)
        problema = request.form.get('problema', '').strip()
        detalhe = request.form.get('descricao', '').strip()[:1000]
        nome, email, erros = svc.ler_identidade(request.form, True)
        erro_problema = svc.validar_problema(eq, problema, detalhe)
        if erro_problema:
            erros.insert(0, erro_problema)
        valores = {'problema': problema, 'descricao': detalhe, 'nome': nome, 'email': email}
        if erros:
            return _pagina_etiqueta(conn, eq, erros, valores, 400, foco='novo')

        repetido = svc.repetido(conn, email, eq, problema)
        if repetido:  # duplo toque ou reenvio do mesmo formulário: não abre outro
            lembrar_chamado(repetido)
            return redirect(url_for('publico.etiqueta_ok', chamado_id=repetido))
        if not e.limitador.permitir(('novo', ip()), 6, 600):
            return _pagina_etiqueta(conn, eq, ['Muitos chamados abertos deste aparelho em pouco tempo. '
                                               'Espere alguns minutos ou fale com o TI.'], valores, 429, foco='novo')
        foto, erro_foto = anexos.salvar_foto(request.files.get('foto'), e.config.upload_folder)
        if erro_foto:
            return _pagina_etiqueta(conn, eq, [erro_foto], valores, 400, foco='novo')
        novo_id, mensagens = svc.abrir_pela_etiqueta(conn, e.correio, eq, nome, email, problema, detalhe, foto)
    e.correio.enviar(mensagens)
    lembrar_chamado(novo_id)
    return redirect(url_for('publico.etiqueta_ok', chamado_id=novo_id))


@bp.post('/e/<codigo>/mais-um')
@exige('chamado.apoiar')
@isento_csrf
def etiqueta_mais_um(codigo):
    e = ext()
    with e.banco.conexao() as conn:
        eq = _equipamento_ativo(conn, codigo) or abort(404)
        nome, email, erros = svc.ler_identidade(request.form, False)
        valores = {'nome': nome, 'email': email}
        chamado_id = request.form.get('chamado', type=int)
        alvo = repo_chamados.obter(conn, chamado_id) if chamado_id else None
        if not alvo or alvo['equipamento_codigo'] != eq['codigo']:
            erros = [svc.MSG_OUTRO_EQUIPAMENTO]
        if erros:
            return _pagina_etiqueta(conn, eq, erros, valores, 400, foco='mais_um')
        if not e.limitador.permitir(('mais_um', ip()), 15, 600):
            return _pagina_etiqueta(conn, eq, ['Muitas tentativas deste aparelho. Espere alguns minutos.'],
                                    valores, 429, foco='mais_um')
        situacao, _, mensagens = svc.apoiar(conn, e.correio, chamado_id, eq, nome, email)
        if situacao == 'fechado':
            return _pagina_etiqueta(conn, eq, [f'O chamado #{chamado_id} acabou de ser concluído pelo TI. '
                                               'Se o problema continua, abra um novo abaixo.'], valores, 409, foco='novo')
        if situacao == 'inexistente':
            return _pagina_etiqueta(conn, eq, [svc.MSG_OUTRO_EQUIPAMENTO],
                                    valores, 400, foco='mais_um')
    e.correio.enviar(mensagens)
    lembrar_chamado(chamado_id, abriu=False)
    return redirect(url_for('publico.etiqueta_ok', chamado_id=chamado_id, mais_um=1,
                            ja=1 if situacao == 'ja' else None))


@bp.get('/e/ok/<int:chamado_id>')
@exige('chamado.abrir')
def etiqueta_ok(chamado_id):
    if chamado_id not in session.get('meus_chamados', []):
        return redirect(url_for('publico.inicio'))
    with ext().banco.conexao() as conn:
        c = repo_chamados.obter(conn, chamado_id) or abort(404)
        eq = repo_eq.obter(conn, c['equipamento_codigo'])
    abriu = chamado_id in session.get('abri', [])
    return render_template('etiqueta_ok.html', c=c, eq=eq, mais_um=request.args.get('mais_um') == '1' or not abriu,
                           ja=request.args.get('ja') == '1', abriu=abriu)


# ---------------------------------------------------------------- login da equipe de TI

def _falhou(conn, login, etapa='senha', auditar=True):
    """Conta a falha no bloqueio progressivo (conta digitada + IP) e na auditoria (contas.autenticar já audita a
    senha errada: auditar=False)."""
    if auditar:
        contas.registrar_falha_login(conn, login, ip(), etapa)
    minutos = bloqueio.registrar_falha(conn, bloqueio.chave_conta(login))
    bloqueio.registrar_falha(conn, bloqueio.chave_ip(ip()))
    if minutos:
        log.warning('Login bloqueado por %s min: conta=%r ip=%s', minutos, (login or '')[:30], ip())


def _bloqueado(conn, login):
    espera = bloqueio.segundos_restantes(conn, bloqueio.chave_conta(login), bloqueio.chave_ip(ip()))
    return f'Muitas tentativas erradas. Espere {bloqueio.esperar_texto(espera)} e tente de novo.' if espera else None


def concluir_login(u, mfa, proximo):
    """Senha (e código do app, se a conta tem) conferidos: abre a sessão no servidor e decide para onde ir.
    Conta que exige app autenticador e ainda não tem vai direto para o cadastro dele (sem acesso a mais nada)."""
    e = ext()
    sid = entrar(u, mfa)
    with e.banco.conexao() as conn:
        bloqueio.registrar_sucesso(conn, u['login'])
        precisa_cadastrar = not mfa and dois_fatores.exigido(conn, u)
        if not precisa_cadastrar:
            contas.registrar_login(conn, u, ip(), mfa)
        aviso = (u['perfil'] == 'admin' and not precisa_cadastrar
                 and sessoes.local_novo(conn, u['login'], ip(), request.headers.get('User-Agent'), sid))
    if aviso:
        e.correio.enviar([notificacoes.login_novo_admin(e.correio, u, ip(), sessoes.navegador_curto(
            request.headers.get('User-Agent')))])
    if precisa_cadastrar:
        return redirect(url_for('ti.app_autenticador', proximo=proximo))
    return redirect(proximo)


@bp.route('/login', methods=['GET', 'POST'])
@publica
@isento_csrf
def login():
    """Login da equipe de TI: usuário + senha e, se a conta tem app autenticador, o código dele (/login/codigo).
    Bloqueio progressivo por conta e por IP (servicos/bloqueio.py); a mensagem não diz se o usuário existe."""
    e = ext()
    erro = None
    proximo = destino_seguro(request.values.get('proximo'), url_for('ti.chamados'))
    with e.banco.conexao() as conn:
        primeiro_acesso = not contas.existe_admin(conn)
    if request.method == 'POST':
        usuario = request.form.get('username', '').strip()[:60]
        senha = request.form.get('password', '')[:300]
        cfg = e.config
        with e.banco.conexao() as conn:
            erro = _bloqueado(conn, usuario)
        if erro:
            pass
        elif primeiro_acesso:
            # Ninguém cadastrado ainda: o login antigo do .env vira o primeiro administrador (e cadastra o app).
            if cfg.admin_senha and iguais(usuario.lower(), cfg.admin_user.lower()) and iguais(senha, cfg.admin_senha):
                with e.banco.conexao() as conn:
                    u = contas.criar_primeiro_admin(conn, cfg.admin_user, cfg.admin_senha, ip())
                if u:
                    log.info('Primeiro administrador criado a partir do .env: %s', u['login'])
                    flash(f'Bem-vindo! O login do .env virou o usuário administrador “{u["login"]}”. Primeiro, '
                          'cadastre o app autenticador; depois coloque o seu nome e cadastre a equipe em Equipe.', 'ok')
                    return concluir_login(u, False, url_for('admin.equipe'))
            with e.banco.conexao() as conn:
                _falhou(conn, usuario)
            erro = 'Usuário ou senha incorretos.'
        else:
            with e.banco.conexao() as conn:
                u = contas.autenticar(conn, usuario, senha, ip())
                if u is None:
                    _falhou(conn, usuario, auditar=False)
                tem_app = u is not None and dois_fatores.ativo(conn, u['login'])
            if u and tem_app:
                guardar_pre_login(u, proximo)
                return redirect(url_for('publico.login_codigo'))
            if u:
                return concluir_login(u, False, proximo)
            erro = 'Usuário ou senha incorretos (ou usuário desativado).'
    return render_template('login.html', erro=erro, proximo=proximo, primeiro_acesso=primeiro_acesso)


@bp.route('/login/codigo', methods=['GET', 'POST'])
@publica
def login_codigo():
    """Segunda etapa do login: código de 6 dígitos do app autenticador (ou um código de recuperação)."""
    e = ext()
    p = pre_login()
    if p is None:
        flash('Entre de novo com usuário e senha.', 'erro')
        return redirect(url_for('publico.login'))
    erro = None
    if request.method == 'POST':
        codigo = request.form.get('codigo', '')[:40]
        with e.banco.conexao() as conn:
            erro = _bloqueado(conn, p['login'])
            if not erro:
                u = contas.obter(conn, p['login'])
                valido = (u is not None and u['ativo'] and u['versao'] == p['versao']
                          and dois_fatores.verificar(conn, Ator(p['login'], 'anonimo', ip()), p['login'], codigo))
                if not valido:
                    _falhou(conn, p['login'], 'codigo')
        if not erro and valido:
            return concluir_login(u, True, p.get('proximo') or url_for('ti.chamados'))
        erro = erro or 'Código não confere. Digite o código que aparece agora no app (ou um código de recuperação).'
    return render_template('login_codigo.html', erro=erro)


@bp.route('/logout')
@publica
def logout():
    """Sai da área do TI (mantém os chamados que o navegador abriu como colaborador)."""
    sair()
    return redirect(url_for('publico.login'))


# ---------------------------------------------------------------- convite da equipe de TI

@bp.route('/convite/<token>', methods=['GET', 'POST'])
@publica
def convite(token):
    """Link do convite (e-mail): a pessoa define a própria senha e, se o perfil exigir, cadastra o app autenticador."""
    e = ext()
    with e.banco.conexao() as conn:
        u = contas.convite_valido(conn, token)
    if u is None:
        return render_template('erro.html', titulo='Convite expirado',
                               texto='Este link de convite expirou ou já foi usado. Peça um novo ao administrador '
                                     'do TI.'), 404
    erro = None
    if request.method == 'POST':
        senha = request.form.get('senha', '')[:300]
        try:
            if senha != request.form.get('senha2', '')[:300]:
                raise contas.Erro('As senhas não conferem.')
            with e.banco.conexao() as conn:
                u = contas.aceitar_convite(conn, token, senha, ip())
        except contas.Erro as err:
            erro = str(err)
        else:
            flash(f'Pronto, {u["nome"].split()[0]}! Sua senha foi definida.', 'ok')
            return concluir_login(u, False, url_for('ti.chamados'))
    return render_template('convite.html', u=u, erro=erro, senha_min=contas.SENHA_MIN)
