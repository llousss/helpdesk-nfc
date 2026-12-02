"""Fase 04 — segurança da área do TI: TOTP (janela, reuso), códigos de recuperação, bloqueio progressivo, sessões
no servidor (revogação, inatividade), reautenticação, convite, política de senha e aviso de login novo de admin."""
import re
import time

import pytest

from helpdesk.seguranca import senhas, totp
from helpdesk.servicos import bloqueio

RFC_SEGREDO = 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'  # '12345678901234567890' em base32 (RFC 6238, apêndice B)


def _tok(cli):
    with cli.session_transaction() as s:
        return s.get('_csrf')


def _get_tok(cli, url):
    cli.get(url)
    return _tok(cli)


def _conta(hd, login, perfil='tecnico', senha='girassol azul no telhado', email=None):
    hd.contas.criar(login, login.title(), perfil, senha)
    if email:
        hd.contas.alterar(login, email=email)


def _ativar_app(hd, cli, login):
    """Cadastra o app autenticador pela tela (sessão já aberta). Devolve os códigos de recuperação."""
    tok = _get_tok(cli, '/conta/app-autenticador')
    r = cli.post('/conta/app-autenticador', data={'_csrf': tok, 'codigo': hd.codigo_totp(login)})
    assert r.status_code == 200, r.data[:300]
    return re.findall(r'\b[A-Z2-9]{5}-[A-Z2-9]{5}\b', r.get_data(as_text=True))


# ---------------------------------------------------------------- TOTP puro

def test_totp_vetores_da_rfc_6238():
    assert totp.codigo(RFC_SEGREDO, 59 // 30) == '287082'
    assert totp.codigo(RFC_SEGREDO, 1111111109 // 30) == '081804'
    assert totp.codigo(RFC_SEGREDO, 2000000000 // 30) == '279037'


def test_totp_janela_de_um_passo_e_sem_reuso():
    agora = 1_800_000_000
    passo = totp.passo_atual(agora)
    for delta in (-1, 0, 1):
        assert totp.verificar(RFC_SEGREDO, totp.codigo(RFC_SEGREDO, passo + delta), 0, agora) == passo + delta
    assert totp.verificar(RFC_SEGREDO, totp.codigo(RFC_SEGREDO, passo - 2), 0, agora) is None
    assert totp.verificar(RFC_SEGREDO, totp.codigo(RFC_SEGREDO, passo + 2), 0, agora) is None
    usado = totp.codigo(RFC_SEGREDO, passo)
    assert totp.verificar(RFC_SEGREDO, usado, passo, agora) is None  # mesmo código de novo: recusado
    assert totp.verificar(RFC_SEGREDO, totp.codigo(RFC_SEGREDO, passo - 1), passo, agora) is None  # mais antigo
    assert totp.verificar(RFC_SEGREDO, '12345', 0, agora) is None
    assert totp.verificar(RFC_SEGREDO, f'{usado[:3]} {usado[3:]}', 0, agora) == passo  # com espaço também vale
    assert totp.uri('ABC', 'ana').startswith('otpauth://totp/HelpDesk%20TI:ana?secret=ABC')


def test_politica_de_senha():
    assert senhas.problema('curta') and 'pelo menos 12' in senhas.problema('curta')
    assert 'vazadas' in senhas.problema('qwerty123456')
    assert 'vazadas' in senhas.problema('Senha12345678')  # maiúscula não engana a lista
    assert 'Sequência' in senhas.problema('abcdefghijklm')
    assert 'repetitiva' in senhas.problema('aaaaaaaaaaaaaa')
    assert 'login' in senhas.problema('ana.souza.ana.souza', login='ana.souza')
    assert senhas.problema('Transportadora#Helpdesk!2026')
    assert senhas.problema('cafe forte no armazem') is None  # frase: ok, sem exigir símbolo/maiúscula
    assert senhas.problema('x' * 201) == 'Senha longa demais.'


# ---------------------------------------------------------------- login com app autenticador

def test_primeiro_acesso_obriga_cadastrar_o_app_antes_de_qualquer_tela(hd):
    cli = hd.cliente()
    r = cli.post('/login', data={'username': 'admin', 'password': 'senha-teste'})
    assert '/conta/app-autenticador' in r.location
    for url in ('/admin', '/admin/equipe', '/admin/configuracoes'):
        r = cli.get(url)
        assert r.status_code == 302 and '/conta/app-autenticador' in r.location, url  # sessão sem identidade
    html = cli.get('/conta/app-autenticador').get_data(as_text=True)
    assert 'data:image/svg+xml' in html and 'Obrigatório' in html  # QR gerado no servidor
    tok = _tok(cli)
    r = cli.post('/conta/app-autenticador', data={'_csrf': tok, 'codigo': '000000'})
    assert 'não confere' in r.get_data(as_text=True)
    codigos = _ativar_app(hd, cli, 'admin')
    assert len(codigos) == 10 and len(set(codigos)) == 10
    assert cli.get('/admin/equipe').status_code == 200
    with hd.conexao() as conn:  # no banco, só o hash dos códigos
        guardados = [r[0] for r in conn.execute("SELECT hash FROM codigos_recuperacao WHERE login = 'admin'")]
    assert len(guardados) == 10 and not set(codigos) & set(guardados)


def test_login_pede_o_codigo_e_nao_aceita_reuso(hd):
    hd.entrar(hd.cliente())  # 1º acesso: admin com app
    cli = hd.cliente()
    r = cli.post('/login', data={'username': 'admin', 'password': 'senha-teste', 'proximo': '/admin/ranking'})
    assert r.location.endswith('/login/codigo')
    assert cli.get('/admin').status_code == 302  # só a senha não abre nada
    tok = _get_tok(cli, '/login/codigo')
    codigo = hd.codigo_totp('admin')
    r = cli.post('/login/codigo', data={'_csrf': tok, 'codigo': codigo})
    assert r.location == '/admin/ranking'
    outro = hd.cliente()  # o mesmo código, em outro navegador, não entra
    outro.post('/login', data={'username': 'admin', 'password': 'senha-teste'})
    r = outro.post('/login/codigo', data={'_csrf': _get_tok(outro, '/login/codigo'), 'codigo': codigo})
    assert r.status_code == 200 and 'não confere' in r.get_data(as_text=True)
    assert [a['depois'] for a in hd.auditoria('login.falha')][-1] == '{"etapa":"codigo"}'


def test_codigo_de_recuperacao_entra_uma_vez(hd):
    cli = hd.cliente()
    cli.post('/login', data={'username': 'admin', 'password': 'senha-teste'})
    codigos = _ativar_app(hd, cli, 'admin')
    for tentativa in (1, 2):
        c = hd.cliente()
        c.post('/login', data={'username': 'admin', 'password': 'senha-teste'})
        r = c.post('/login/codigo', data={'_csrf': _get_tok(c, '/login/codigo'), 'codigo': codigos[0].lower()})
        if tentativa == 1:
            assert r.status_code == 302 and c.get('/admin').status_code == 200
        else:
            assert r.status_code == 200  # já usado
    assert hd.auditoria('seguranca.codigo_recuperacao')[0]['depois'] == '{"restantes":9}'


def test_pre_login_expira(hd, monkeypatch):
    hd.entrar(hd.cliente())
    cli = hd.cliente()
    cli.post('/login', data={'username': 'admin', 'password': 'senha-teste'})
    with cli.session_transaction() as s:
        s['pre_login'] = {**s['pre_login'], 'ate': time.time() - 1}
    r = cli.get('/login/codigo')
    assert r.status_code == 302 and r.location.endswith('/login')


def test_tecnico_com_app_obrigatorio_pela_configuracao(hd):
    hd.entrar_como('chefe', 'admin')  # com administrador cadastrado, o login do .env não vale mais
    _conta(hd, 'ana.souza')
    cli = hd.cliente()
    assert hd.logar(cli, 'ana.souza', 'girassol azul no telhado').status_code == 302
    assert cli.get('/admin').status_code == 200  # padrão: app opcional para técnico
    with hd.conexao() as conn:
        conn.execute("INSERT INTO configuracoes (chave, valor) VALUES ('seguranca', '{\"totp_tecnico_obrigatorio\": true}') "
                     "ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor")
    r = cli.get('/admin')  # a sessão aberta passa a dever o app
    assert r.status_code == 302 and '/conta/app-autenticador' in r.location
    _ativar_app(hd, cli, 'ana.souza')
    assert cli.get('/admin').status_code == 200


# ---------------------------------------------------------------- bloqueio progressivo

def test_bloqueio_por_conta_mesmo_com_a_senha_certa_e_igual_para_quem_nao_existe(hd):
    _conta(hd, 'ana.souza')
    for _ in range(5):
        hd.cliente().post('/login', data={'username': 'ana.souza', 'password': 'errada errada errada'})
        hd.cliente().post('/login', data={'username': 'fantasma', 'password': 'errada errada errada'})
    r = hd.cliente().post('/login', data={'username': 'ana.souza', 'password': 'girassol azul no telhado'})
    assert r.status_code == 200 and 'Muitas tentativas' in r.get_data(as_text=True)
    r2 = hd.cliente().post('/login', data={'username': 'fantasma', 'password': 'qualquer coisa aqui'})
    assert 'Muitas tentativas' in r2.get_data(as_text=True)  # não revela se o usuário existe
    with hd.conexao() as conn:
        assert bloqueio.segundos_restantes(conn, bloqueio.chave_conta('ana.souza')) <= 61


def test_bloqueio_progressivo_dobra_e_tem_teto(hd):
    with hd.conexao() as conn:
        minutos = [bloqueio.registrar_falha(conn, 'conta:x') for _ in range(12)]
        minutos_ip = [bloqueio.registrar_falha(conn, 'ip:1.2.3.4') for _ in range(30)]
    assert minutos == [0, 0, 0, 0, 1, 2, 4, 8, 15, 15, 15, 15]
    assert minutos_ip[:19] == [0] * 19 and minutos_ip[19:25] == [1, 2, 4, 8, 16, 32] and max(minutos_ip) == 60


def test_bloqueio_por_ip_entre_contas(hd):
    for i in range(20):
        hd.cliente().post('/login', data={'username': f'tentativa{i}', 'password': 'errada errada errada'})
    r = hd.cliente().post('/login', data={'username': 'admin', 'password': 'senha-teste'})
    assert 'Muitas tentativas' in r.get_data(as_text=True)


def test_admin_desbloqueia_na_equipe(hd):
    tok = hd.entrar()
    _conta(hd, 'ana.souza')
    for _ in range(5):
        hd.cliente().post('/login', data={'username': 'ana.souza', 'password': 'errada errada errada'})
    assert 'login bloqueado' in hd.c.get('/admin/equipe').get_data(as_text=True)
    hd.c.post('/admin/equipe', data={'_csrf': tok, 'acao': 'desbloquear', 'login': 'ana.souza'})
    with hd.conexao() as conn:
        assert bloqueio.segundos_restantes(conn, bloqueio.chave_conta('ana.souza')) == 0
    assert hd.auditoria('seguranca.desbloquear')


# ---------------------------------------------------------------- sessões no servidor

def test_sessao_revogada_pelo_admin_cai_na_hora(hd):
    tok = hd.entrar()
    _conta(hd, 'ana.souza')
    ana = hd.cliente()
    hd.logar(ana, 'ana.souza', 'girassol azul no telhado')
    assert ana.get('/admin').status_code == 200
    html = hd.c.get('/admin/equipe').get_data(as_text=True)
    sid = re.search(r'name="sessao" value="(\d+)"', html).group(1)
    hd.c.post('/admin/equipe', data={'_csrf': tok, 'acao': 'encerrar_sessao', 'login': 'ana.souza', 'sessao': sid})
    assert ana.get('/admin').status_code == 302
    assert hd.auditoria('sessao.encerrar')[0]['alvo_id'] == 'ana.souza'


def test_pessoa_encerra_as_proprias_outras_sessoes_e_nao_as_dos_outros(hd):
    hd.entrar_como('chefe', 'admin')  # com administrador cadastrado, o login do .env não vale mais
    _conta(hd, 'ana.souza')
    _conta(hd, 'bia.lima', senha='cadeira torta da cozinha')
    a1, a2, bia = hd.cliente(), hd.cliente(), hd.cliente()
    hd.logar(a1, 'ana.souza', 'girassol azul no telhado')
    hd.logar(a2, 'ana.souza', 'girassol azul no telhado')
    hd.logar(bia, 'bia.lima', 'cadeira torta da cozinha')
    with hd.conexao() as conn:
        sid_bia = conn.execute("SELECT id FROM sessoes WHERE login = 'bia.lima'").fetchone()[0]
    tok = _get_tok(a1, '/admin/minha-senha')
    a1.post('/admin/minha-senha', data={'_csrf': tok, 'acao': 'encerrar', 'sessao': sid_bia})
    assert bia.get('/admin').status_code == 200  # não é dela: nada acontece
    a1.post('/admin/minha-senha', data={'_csrf': tok, 'acao': 'encerrar_outras'})
    assert a2.get('/admin').status_code == 302 and a1.get('/admin').status_code == 200


def test_sessao_expira_por_inatividade_e_sair_encerra_no_servidor(hd):
    hd.entrar_como('chefe', 'admin')  # com administrador cadastrado, o login do .env não vale mais
    _conta(hd, 'ana.souza')
    cli = hd.cliente()
    hd.logar(cli, 'ana.souza', 'girassol azul no telhado')
    with hd.conexao() as conn:
        conn.execute("UPDATE sessoes SET ultimo_uso = '2020-01-01 00:00:00' WHERE login = 'ana.souza'")
    assert cli.get('/admin').status_code == 302
    with hd.conexao() as conn:
        assert conn.execute("SELECT motivo FROM sessoes WHERE login = 'ana.souza'").fetchone()[0] == 'expirou'
    hd.logar(cli, 'ana.souza', 'girassol azul no telhado')
    with cli.session_transaction() as s:
        token = s['sid']
    cli.get('/logout')
    copia = hd.cliente()  # cookie copiado antes de sair não vale mais
    with copia.session_transaction() as s:
        s['sid'] = token
    assert copia.get('/admin').status_code == 302


def test_cookie_antigo_sem_sessao_no_servidor_nao_entra(hd):
    _conta(hd, 'ana.souza')
    cli = hd.cliente()
    with cli.session_transaction() as s:
        s['usuario'], s['versao'], s['ti_ate'] = 'ana.souza', 1, time.time() + 3600
    assert cli.get('/admin').status_code == 302


def test_trocar_a_propria_senha_mantem_esta_sessao_e_derruba_as_outras(hd):
    hd.entrar_como('chefe', 'admin')  # com administrador cadastrado, o login do .env não vale mais
    _conta(hd, 'ana.souza')
    a1, a2 = hd.cliente(), hd.cliente()
    hd.logar(a1, 'ana.souza', 'girassol azul no telhado')
    hd.logar(a2, 'ana.souza', 'girassol azul no telhado')
    tok = _get_tok(a1, '/admin/minha-senha')
    a1.post('/admin/minha-senha', data={'_csrf': tok, 'acao': 'senha', 'atual': 'girassol azul no telhado',
                                        'nova': 'janela aberta pro quintal', 'nova2': 'janela aberta pro quintal'})
    assert a1.get('/admin').status_code == 200 and a2.get('/admin').status_code == 302


# ---------------------------------------------------------------- reautenticação

def test_mudar_perfil_pede_reautenticacao_com_senha_e_codigo(hd):
    tok = hd.entrar()
    _conta(hd, 'ana.souza')
    dados = {'_csrf': tok, 'acao': 'perfil', 'login': 'ana.souza', 'perfil': 'admin'}
    r = hd.c.post('/admin/equipe', data=dados)
    assert '/conta/confirmar' in r.location and hd.contas.obter('ana.souza')['perfil'] == 'tecnico'
    r = hd.c.post('/conta/confirmar', data={'_csrf': tok, 'senha': 'senha-teste', 'codigo': '000000',
                                            'proximo': '/admin/equipe'})
    assert 'não conferem' in r.get_data(as_text=True)
    r = hd.c.post('/conta/confirmar', data={'_csrf': tok, 'senha': 'senha-teste', 'codigo': hd.codigo_totp('admin'),
                                            'proximo': '/admin/equipe'})
    assert r.location == '/admin/equipe'
    hd.c.post('/admin/equipe', data=dados)
    assert hd.contas.obter('ana.souza')['perfil'] == 'admin'
    assert hd.auditoria('seguranca.reautenticar')
    with hd.conexao() as conn:  # passou a validade: pede de novo
        conn.execute("UPDATE sessoes SET reauth_ate = '2020-01-01 00:00:00'")
    r = hd.c.post('/admin/equipe', data={**dados, 'perfil': 'tecnico'})
    assert '/conta/confirmar' in r.location


def test_reautenticacao_vale_so_para_a_sessao_que_confirmou(hd):
    adm = hd.entrar_como('chefe', 'admin', reautenticado=True)
    outro = hd.cliente()
    hd.sessao_ti(outro, 'chefe')
    _conta(hd, 'ana.souza')
    r = outro.post('/admin/equipe', data={'_csrf': 'tok-chefe', 'acao': 'perfil', 'login': 'ana.souza',
                                          'perfil': 'admin'})
    assert '/conta/confirmar' in r.location
    adm.cliente.post('/admin/equipe', data={'_csrf': adm.token, 'acao': 'perfil', 'login': 'ana.souza',
                                            'perfil': 'admin'})
    assert hd.contas.obter('ana.souza')['perfil'] == 'admin'


def test_admin_redefine_o_app_de_outra_pessoa(hd):
    adm = hd.entrar_como('chefe', 'admin', reautenticado=True)
    _conta(hd, 'ana.souza')
    ana = hd.cliente()
    hd.logar(ana, 'ana.souza', 'girassol azul no telhado')
    _ativar_app(hd, ana, 'ana.souza')
    dados = {'_csrf': adm.token, 'acao': 'redefinir_app', 'login': 'ana.souza', 'motivo': 'perdeu o celular'}
    adm.cliente.post('/admin/equipe', data=dados)
    assert ana.get('/admin').status_code == 302  # sessões dela caíram
    with hd.conexao() as conn:
        r = conn.execute("SELECT totp_segredo FROM usuarios WHERE login = 'ana.souza'").fetchone()
    assert r[0] is None
    assert 'perdeu o celular' in hd.auditoria('seguranca.totp_redefinir')[0]['depois']


# ---------------------------------------------------------------- convite e desativar com transferência

def test_convite_por_email_define_a_senha_uma_vez(hd):
    adm = hd.entrar_como('chefe', 'admin', reautenticado=True)
    r = adm.cliente.post('/admin/equipe', data={'_csrf': adm.token, 'acao': 'convidar', 'login': 'ana.souza',
                                                'nome': 'Ana Souza', 'perfil': 'tecnico',
                                                'email': 'ana.souza@empresa.exemplo'})
    assert r.status_code == 200 and 'Convite de' in r.get_data(as_text=True)
    dest, assunto, corpo = hd.correio.corpos[-1]
    assert dest == 'ana.souza@empresa.exemplo' and 'Convite' in assunto
    link = re.search(r'(/convite/[\w-]+)', corpo).group(1)
    assert hd.logar(hd.cliente(), 'ana.souza', 'qualquer coisa aqui').status_code == 200  # sem senha ainda
    cli = hd.cliente()
    tok = _get_tok(cli, link)
    r = cli.post(link, data={'_csrf': tok, 'senha': 'qwerty123456', 'senha2': 'qwerty123456'})
    assert 'vazadas' in r.get_data(as_text=True)
    r = cli.post(link, data={'_csrf': tok, 'senha': 'girassol azul no telhado', 'senha2': 'girassol azul no telhado'})
    assert r.status_code == 302 and cli.get('/admin').status_code == 200
    assert hd.cliente().get(link).status_code == 404  # link usado não vale de novo
    with hd.conexao() as conn:
        assert conn.execute("SELECT convite_hash FROM usuarios WHERE login = 'ana.souza'").fetchone()[0] is None
    assert {'equipe.convidar', 'equipe.convite_aceito'} <= {a['acao'] for a in hd.auditoria()}


def test_convite_de_admin_cai_no_cadastro_do_app(hd):
    adm = hd.entrar_como('chefe', 'admin', reautenticado=True)
    adm.cliente.post('/admin/equipe', data={'_csrf': adm.token, 'acao': 'convidar', 'login': 'bia', 'nome': 'Bia',
                                            'perfil': 'admin', 'email': 'bia@empresa.exemplo'})
    link = re.search(r'(/convite/[\w-]+)', hd.correio.corpos[-1][2]).group(1)
    cli = hd.cliente()
    r = cli.post(link, data={'_csrf': _get_tok(cli, link), 'senha': 'farol aceso na baia', 'senha2': 'farol aceso na baia'})
    assert '/conta/app-autenticador' in r.location
    assert cli.get('/admin/equipe').status_code == 302


def test_desativar_passa_os_chamados_abertos(hd):
    adm = hd.entrar_como('chefe', 'admin')
    _conta(hd, 'ana.souza')
    _conta(hd, 'bia.lima', senha='cadeira torta da cozinha')
    hd.c.post('/abrir-chamado', data={'nome': 'Zé', 'email': 'ze@empresa.exemplo', 'descricao': 'sem rede'})
    cid = hd.ultimo_id()
    with hd.conexao() as conn:
        conn.execute("UPDATE chamados SET responsavel = 'ana.souza', status = 'Em Andamento' WHERE id = ?", (cid,))
    adm.cliente.post('/admin/equipe', data={'_csrf': adm.token, 'acao': 'desativar', 'login': 'ana.souza',
                                            'transferir_para': 'bia.lima'})
    assert hd.chamado(cid)['responsavel'] == 'bia.lima'
    assert not hd.contas.obter('ana.souza')['ativo']
    assert hd.auditoria('equipe.transferir')[0]['alvo_id'] == 'ana.souza'


# ---------------------------------------------------------------- aviso de login novo de administrador

def test_aviso_de_login_de_admin_de_lugar_novo(hd):
    hd.entrar(hd.cliente())
    hd.contas.alterar('admin', email='chefe@empresa.exemplo')
    antes = len(hd.correio.enviados)
    cli = hd.cliente()
    cli.environ_base['HTTP_USER_AGENT'] = 'Mozilla/5.0 (Windows NT 10.0) Chrome/130.0'
    hd.logar(cli)
    novos = hd.correio.enviados[antes:]
    assert [d for d, a in novos if 'Novo acesso de administrador' in a] == ['chefe@empresa.exemplo']
    antes = len(hd.correio.enviados)
    cli2 = hd.cliente()
    cli2.environ_base['HTTP_USER_AGENT'] = 'Mozilla/5.0 (Windows NT 10.0) Chrome/130.0'
    hd.logar(cli2)
    assert not [a for _, a in hd.correio.enviados[antes:] if 'Novo acesso' in a]  # mesmo lugar: sem aviso


@pytest.mark.parametrize('url', ['/conta/confirmar', '/admin/minha-senha'])
def test_paginas_da_conta_pedem_login(hd, url):
    r = hd.cliente().get(url)
    assert r.status_code == 302 and '/login' in r.location


# ---------------------------------------------------------------- HTTPS interno

def test_https_redireciona_menos_as_etiquetas_e_hsts_so_em_https(pasta):
    import apoio
    hd = apoio.Contexto(pasta, https_url='https://suporte.teste', hsts_segundos=600, cookie_seguro=True)
    r = hd.c.get('/login?proximo=/admin')
    assert r.status_code == 308 and r.location == 'https://suporte.teste/login?proximo=/admin'
    r = hd.c.post('/login', data={'username': 'x', 'password': 'y'})
    assert r.status_code == 308  # POST continua POST no https
    assert hd.c.get('/e/TI-0001').status_code != 308  # etiqueta impressa em http continua funcionando
    assert 'Strict-Transport-Security' not in hd.c.get('/e/TI-0001').headers
    r = hd.c.get('/login', base_url='https://suporte.teste')
    assert r.status_code == 200 and r.headers['Strict-Transport-Security'] == 'max-age=600'
    hd2 = apoio.Contexto(pasta, https_url='https://suporte.teste', https_exceto_etiquetas=False)
    assert hd2.c.get('/e/TI-0001').status_code == 308
    # a API do agente nunca é redirecionada (as máquinas falam http, com pedido e resposta assinados)
    assert hd2.c.post('/api/agente/v1/vida', data=b'{}').status_code != 308
    assert hd2.c.get('/api/agente/v1/comandos').status_code != 308


def test_https_url_invalido_nao_sobe():
    from helpdesk.config import Config, ConfigErro
    for ruim in ('http://suporte', 'https://suporte/caminho', 'suporte'):
        with pytest.raises(ConfigErro):
            Config.do_ambiente(env={'HTTPS_URL': ruim, 'SECRET_KEY': 'x' * 40})


def test_proxy_so_vale_vindo_do_proprio_proxy(pasta):
    import apoio
    hd = apoio.Contexto(pasta, proxy_confiavel=1, https_url='https://suporte.teste')
    falso = {'X-Forwarded-For': '203.0.113.99', 'X-Forwarded-Proto': 'https'}
    r = hd.c.get('/login', headers=falso, environ_base={'REMOTE_ADDR': '198.51.100.50'})
    assert r.status_code == 308  # cabeçalho forjado por quem não é o proxy: ignorado (continua http)
    r = hd.c.get('/login', headers=falso, environ_base={'REMOTE_ADDR': '127.0.0.1'})
    assert r.status_code == 200  # veio do proxy: https de verdade
    for _ in range(20):  # IP forjado não escapa do bloqueio por IP
        hd.cliente().post('/login', data={'username': f'x{_}', 'password': 'errada errada'},
                          headers={'X-Forwarded-For': f'203.0.113.{_}'},
                          environ_base={'REMOTE_ADDR': '198.51.100.50'}, base_url='https://suporte.teste')
    with hd.conexao() as conn:
        assert conn.execute("SELECT falhas FROM bloqueios WHERE chave = 'ip:198.51.100.50'").fetchone()[0] == 20


# ------------------------------------------------- correções do security-review (10/11/2026)

def test_sessao_so_com_senha_nao_troca_app_cadastrado_em_outro_navegador(hd):
    """Senha vazada antes do 1º cadastro: a sessão do invasor (só senha) cai quando o dono cadastra o app e,
    mesmo que continuasse válida, não consegue cadastrar outro app por cima."""
    invasor = hd.cliente()
    r = invasor.post('/login', data={'username': 'admin', 'password': 'senha-teste'})
    assert '/conta/app-autenticador' in r.location  # sessão pendente (falta o app)
    hd.entrar(hd.cliente())  # o administrador verdadeiro cadastra o app no celular dele
    with hd.conexao() as conn:
        segredo = conn.execute("SELECT totp_segredo FROM usuarios WHERE login = 'admin'").fetchone()[0]
    r = invasor.get('/conta/app-autenticador')
    assert r.status_code == 302 and r.location.startswith('/login')  # a sessão dele caiu

    # Mesmo forçando a sessão a continuar válida (defesa em profundidade), não troca o app:
    invasor = hd.cliente()
    invasor.post('/login', data={'username': 'admin', 'password': 'senha-teste'})  # vai para /login/codigo
    hd.sessao_ti(invasor, 'admin')
    with hd.conexao() as conn:
        conn.execute("UPDATE sessoes SET mfa_em = NULL WHERE login = 'admin'")
    r = invasor.get('/conta/app-autenticador')
    assert r.status_code == 302 and r.location.startswith('/login')
    with hd.conexao() as conn:
        assert conn.execute("SELECT totp_segredo FROM usuarios WHERE login = 'admin'").fetchone()[0] == segredo


@pytest.mark.parametrize('acao', ['criar', 'convidar'])
def test_criar_ou_convidar_conta_pede_confirmacao_de_identidade(hd, acao):
    adm = hd.entrar_como('chefe', 'admin')  # sem reautenticação
    r = adm.cliente.post('/admin/equipe', data={'_csrf': adm.token, 'acao': acao, 'login': 'intruso', 'nome': 'X',
                                                'perfil': 'admin', 'email': 'x@empresa.exemplo',
                                                'senha': 'farol aceso na baia', 'senha2': 'farol aceso na baia'})
    assert r.status_code == 302 and '/conta/confirmar' in r.location
    assert hd.contas.obter('intruso') is None


def test_redefinir_senha_de_outra_pessoa_pede_confirmacao_de_identidade(hd):
    hd.contas.criar('ana.souza', 'Ana', 'tecnico', 'girassol azul no telhado')
    adm = hd.entrar_como('chefe', 'admin')
    r = adm.cliente.post('/admin/equipe', data={'_csrf': adm.token, 'acao': 'senha', 'login': 'ana.souza',
                                                'senha': 'farol aceso na baia', 'senha2': 'farol aceso na baia'})
    assert r.status_code == 302 and '/conta/confirmar' in r.location
    hd.reautenticar(adm.cliente)
    r = adm.cliente.post('/admin/equipe', data={'_csrf': adm.token, 'acao': 'senha', 'login': 'ana.souza',
                                                'senha': 'farol aceso na baia', 'senha2': 'farol aceso na baia'})
    assert r.status_code == 302 and '/conta/confirmar' not in r.location
    assert hd.logar(hd.cliente(), 'ana.souza', 'farol aceso na baia').status_code == 302


def test_https_atras_do_proxy_pelo_waitress_de_verdade_sem_loop(pasta):
    """Regressão de 11/11/2026: o Waitress apagava o X-Forwarded-Proto do Caddy e o app redirecionava em loop."""
    import threading
    import urllib.request

    import apoio
    from waitress import create_server

    from helpdesk.seguranca.proxy import opcoes_waitress
    hd = apoio.Contexto(pasta, proxy_confiavel=1, https_url='https://suporte.teste', cookie_seguro=True)
    servidor = create_server(hd.app, host='127.0.0.1', port=0, threads=2, **opcoes_waitress(hd.config))
    threading.Thread(target=servidor.run, daemon=True).start()
    porta = servidor.effective_port

    class SemSeguir(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **kw):
            return None
    abrir = urllib.request.build_opener(SemSeguir).open
    try:
        def status(cab):
            try:
                return abrir(urllib.request.Request(f'http://127.0.0.1:{porta}/login', headers=cab), timeout=10).status
            except urllib.error.HTTPError as e:
                return e.code
        assert status({'X-Forwarded-Proto': 'https', 'X-Forwarded-For': '198.51.100.66'}) == 200  # veio pelo Caddy
        assert status({}) == 308  # http direto continua indo para o https
    finally:
        servidor.close()
    assert opcoes_waitress(apoio.Contexto(pasta).config) == {}  # sem proxy: Waitress padrão
