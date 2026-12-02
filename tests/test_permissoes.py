"""Matriz de permissões: cada rota × cada papel, e a regra "toda rota declara permissão"."""
import io
import re

import pytest
from conftest import JPEG
from flask import Flask

from helpdesk.seguranca import permissoes as P

PAPEIS_LOGADOS = (P.COLABORADOR, P.GESTOR, P.TECNICO, P.ADMIN)


# ---------------------------------------------------------------- a matriz em si

def test_matriz_espelha_a_tabela_do_contexto_comum():
    m = P.MATRIZ
    # abrir chamado e dar +1: todo mundo (inclusive sem login, pela rede local)
    for papel in P.PAPEIS:
        assert {'chamado.abrir', 'chamado.apoiar', 'conhecimento.ver'} <= m[papel]
    # os próprios chamados: quem tem login
    for papel in PAPEIS_LOGADOS:
        assert 'chamado.proprio.ver' in m[papel]
    assert 'chamado.proprio.ver' not in m[P.ANONIMO]
    # fila, inventário, agente e ações de baixo risco: técnico e admin
    for acao in ('chamado.ver', 'chamado.atribuir', 'chamado.nota_interna', 'equipamento.editar',
                 'etiqueta.imprimir', 'agente.ver', 'remoto.baixo_risco', 'relatorio.operacional'):
        assert {p for p in P.PAPEIS if acao in m[p]} == {P.TECNICO, P.ADMIN}, acao
    # só admin
    for acao in ('remoto.alto_risco', 'chamado.excluir', 'anexo.excluir', 'chamado.historico.editar',
                 'equipe.gerenciar', 'config.gerenciar', 'auditoria.ver', 'relatorio.todos'):
        assert {p for p in P.PAPEIS if acao in m[p]} == {P.ADMIN}, acao
    # gestor: relatórios do setor, nada da fila do TI
    assert 'relatorio.setor' in m[P.GESTOR] and 'chamado.ver' not in m[P.GESTOR]
    # admin pode tudo o que o técnico pode
    assert m[P.TECNICO] <= m[P.ADMIN]


def test_negar_por_padrao():
    assert not P.pode(None, 'chamado.ver')
    assert not P.pode({'papel': 'admin', 'ativo': False}, 'chamado.ver')  # inativo = anônimo
    assert not P.pode({'papel': 'chefao', 'ativo': True}, 'chamado.ver')  # perfil fora da matriz = anônimo
    assert P.pode({'papel': 'admin', 'ativo': True}, 'chamado.excluir')
    with pytest.raises(ValueError):
        P.pode(None, 'acao.que.nao.existe')
    with pytest.raises(ValueError):
        P.exige('acao.que.nao.existe')


def test_regras_por_recurso():
    ana = {'papel': P.COLABORADOR, 'ativo': True, 'email': 'ana@empresa.exemplo'}
    assert P.pode(ana, 'chamado.proprio.ver')  # sem recurso: só o papel (ex.: mostrar o menu)
    assert P.pode(ana, 'chamado.proprio.ver', {'email': 'ANA@empresa.exemplo'})
    assert not P.pode(ana, 'chamado.proprio.ver', {'email': 'bia@empresa.exemplo'})
    gestor = {'papel': P.GESTOR, 'ativo': True, 'setor': 'RH'}
    assert P.pode(gestor, 'relatorio.setor', {'setor': 'RH'})
    assert not P.pode(gestor, 'relatorio.setor', {'setor': 'Financeiro'})
    assert P.pode({'papel': P.ADMIN, 'ativo': True}, 'relatorio.setor', {'setor': 'Financeiro'})


# ---------------------------------------------------------------- toda rota declara permissão

def test_todas_as_rotas_declaram_permissao(hd):
    assert P.rotas_sem_permissao(hd.app) == []


def test_rota_nova_sem_permissao_e_detectada():
    app = Flask(__name__)

    @app.route('/esquecida')
    def esquecida():
        return 'x'

    @app.route('/ok')
    @P.publica
    def ok():
        return 'x'

    assert P.rotas_sem_permissao(app) == ['esquecida']


def test_app_nao_sobe_com_rota_sem_permissao(hd, monkeypatch):
    from helpdesk import create_app, web
    original = web.registrar

    def registrar_com_rota_esquecida(app):
        original(app)
        app.add_url_rule('/esquecida', 'esquecida', lambda: 'x')

    monkeypatch.setattr(web, 'registrar', registrar_com_rota_esquecida)
    with pytest.raises(RuntimeError, match='esquecida'):
        create_app(hd.config, migrar=False)


# ---------------------------------------------------------------- cada rota × cada papel

@pytest.fixture
def cenario(hd):
    """Equipamento, chamado com foto (anexo) e um usuário logado de cada papel."""
    tok = hd.entrar()
    cod = hd.cadastrar(tok)
    hd.abrir(hd.cliente(), cod, foto=(io.BytesIO(JPEG), 'f.jpg'))
    cid = hd.ultimo_id()
    arquivo = hd.chamado(cid)['anexos']['imagens'][0]
    logins = {papel: f'u.{papel}' for papel in PAPEIS_LOGADOS}
    for papel, login in logins.items():
        hd.entrar_como(login, papel)
    with hd.conexao() as conn:
        anexo_id = conn.execute('SELECT id FROM anexos WHERE chamado_id = ?', (cid,)).fetchone()[0]
        conn.execute("INSERT INTO artigo_imagens (artigo_id, arquivo, criado_em) VALUES (1, 'x.png', '2026-01-01')")
        conn.execute("UPDATE artigos SET publicado = 1 WHERE id = 1")
        slug = conn.execute('SELECT slug FROM artigos WHERE id = 1').fetchone()[0]
        conn.execute("INSERT INTO avisos (titulo, nivel, criado_em) VALUES ('ERP fora', 'aviso', '2026-01-01')")
        # inventário (fase 03): suprimento com estoque, plano de preventiva e anexo (NF) do equipamento
        suprimento_id = conn.execute("INSERT INTO suprimentos (nome, estoque, minimo, criado_em) "
                                     "VALUES ('Toner', 50, 1, '2026-01-01')").lastrowid
        plano_id = conn.execute("INSERT INTO manutencao_planos (codigo, descricao, intervalo_dias, criado_em) "
                                "VALUES (?, 'Limpeza', 90, '2026-01-01')", (cod,)).lastrowid
        (hd.pasta / 'uploads' / 'EQP_teste.pdf').write_bytes(b'%PDF-1.4 teste')
        anexo_eq_id = conn.execute("INSERT INTO equipamento_anexos (codigo, arquivo, nome_original, tamanho, tipo, "
                                   "criado_em) VALUES (?, 'EQP_teste.pdf', 'nf.pdf', 14, 'pdf', '2026-01-01')",
                                   (cod,)).lastrowid
        filtro_id = conn.execute("INSERT INTO filtros_salvos (login, nome, consulta, criado_em) "
                                 "VALUES ('u.tecnico', 'Meu', 'visao=meus', '2026-01-01')").lastrowid
    # agente (fase 05): um código de registro, um dispositivo e uma versão (sem arquivo: download dá 404)
    with hd.conexao() as conn:
        from helpdesk.servicos import agente
        from helpdesk.servicos.auditoria import PAINEL
        agente.gerar_codigo(conn, PAINEL, 'unico')
        registro_id = conn.execute('SELECT MAX(id) FROM agente_registros').fetchone()[0]
        conn.execute("INSERT INTO dispositivos (id, chave_publica, hostname, criado_em) VALUES (?, 'x', 'PC1', "
                     "'2026-01-01')", ('d' * 32,))
        versao_id = conn.execute(
            "INSERT INTO agente_versoes (versao, arquivo, sha256, tamanho, manifesto, assinatura, enviada_em) "
            "VALUES ('1.0.1', 'agente-1.0.1.zip', 'x', 1, '{}', 'x', '2026-01-01')").lastrowid
        # ações remotas (fase 06): uma ação já terminada (cancelar devolve aviso, não erro)
        acao_id = conn.execute(
            "INSERT INTO acoes_remotas (comando_id, dispositivo_id, acao, risco, parametros, resumo, motivo, situacao, "
            "pedido_por, pedido_em, expira_em) VALUES (?, ?, 'dns_limpar', 'baixo', '{}', 'PC1 · DNS', 'teste', "
            "'concluida', 'admin', '2026-01-01', '2026-01-02')", ('c' * 32, 'd' * 32)).lastrowid
    return {'dispositivo_id': 'd' * 32, 'registro_id': registro_id, 'versao_id': versao_id, 'acao': 'parar',
            'acao_id': acao_id, 'comando_id': 'c' * 32,
            'versao': '1.0.1', 'codigo': cod, 'id': cid, 'chamado_id': cid, 'filename': arquivo, 'logins': logins,
            'anexo_id': anexo_id, 'interna_id': 999999, 'formato': 'csv',  # fase 07: sino (inexistente: 404) e planilha
            'tabela': 'por_categoria',  # fase 08: exportação dos relatórios
            'slug': slug, 'artigo_id': 1, 'imagem_id': 1, 'aviso_id': 1, 'suprimento_id': suprimento_id,
            'plano_id': plano_id, 'anexo_eq_id': anexo_eq_id, 'filtro_id': filtro_id, 'macro_id': 1, 'regra_id': 1,
            'token': 'convite-inexistente'}


def _cliente(hd, cenario, papel):
    cli = hd.cliente()
    with cli.session_transaction() as s:
        s['_csrf'] = 'tok'  # o CSRF passa: o que se testa aqui é a permissão
        if papel == P.COLABORADOR:  # colaborador entra pelo portal (sessão própria)
            s['colab'], s['colab_versao'], s['colab_ate'] = 'u.colaborador@empresa.exemplo', 1, 9e12
    if papel not in (P.ANONIMO, P.COLABORADOR):  # sessão do TI no servidor, já reautenticada: aqui se testa o papel
        hd.sessao_ti(cli, cenario['logins'][papel], reautenticado=True, csrf='tok')
    return cli


def _casos(app):
    for regra in app.url_map.iter_rules():
        if regra.endpoint == 'static':
            continue
        for metodo in sorted(regra.methods & {'GET', 'POST'}):
            yield regra, metodo


def test_cada_rota_para_cada_papel(hd, cenario):
    verificados = 0
    for regra, metodo in _casos(hd.app):
        acao = hd.app.view_functions[regra.endpoint].permissao
        url = regra.rule
        for nome in regra.arguments:
            url = re.sub(r'<(?:[a-z]+:)?' + nome + '>', str(cenario[nome]), url)
        for papel in P.PAPEIS:
            usuario = None if papel == P.ANONIMO else {'papel': papel, 'ativo': True}
            permitido = acao is None or P.pode(usuario, acao)
            cli = _cliente(hd, cenario, papel)
            r = cli.open(url, method=metodo, data={'_csrf': 'tok'} if metodo == 'POST' else None)
            # sem login: TI vai para /login; portal vai para /entrar (código no e-mail)
            destino = (r.location or '') if r.status_code == 302 else ''
            proprias = regra.endpoint in ('publico.logout', 'colaborador.sair', 'colaborador.entrar_codigo',
                                          'publico.login_codigo', 'ti.app_autenticador')  # pedem login antes
            para_login_ti = '/login' in destino and not proprias
            para_entrar = '/entrar' in destino and not proprias
            foi_para_login = para_login_ti or para_entrar
            onde = f'{metodo} {url} como {papel} (permissão {acao!r})'
            if permitido:
                # sem sessão do portal (anônimo ou conta do TI), o portal pede o código do e-mail: não é negação
                ok_entrar = not para_entrar or papel != P.COLABORADOR
                desligado = regra.endpoint.startswith('agente_api.') and r.status_code == 503  # AGENTE_MODO
                assert (r.status_code < 500 or desligado) and r.status_code != 403 and not para_login_ti and ok_entrar, \
                    f'{onde}: devia passar, veio {r.status_code} {destino}'
            elif papel == P.ANONIMO or papel == P.COLABORADOR:
                # colaborador do portal numa rota do TI: vai para o login do TI (pode ser um técnico)
                assert foi_para_login, f'{onde}: devia ir para o login, veio {r.status_code}'
            else:
                assert r.status_code == 403, f'{onde}: devia ser 403, veio {r.status_code}'
            verificados += 1
    assert verificados >= 5 * 50  # todas as rotas atuais × 5 papéis


def test_menu_e_botoes_seguem_a_permissao(hd, cenario):
    html_tec = _cliente(hd, cenario, P.TECNICO).get('/admin').get_data(as_text=True)
    html_adm = _cliente(hd, cenario, P.ADMIN).get('/admin').get_data(as_text=True)
    assert '/admin/equipe' not in html_tec and '/admin/equipe' in html_adm
    assert '/admin/configuracoes' not in html_tec and '/admin/configuracoes' in html_adm
    tela = f'/admin/chamado/{cenario["id"]}'  # excluir fica na tela do chamado (fase 03)
    html_tec = _cliente(hd, cenario, P.TECNICO).get(tela).get_data(as_text=True)
    html_adm = _cliente(hd, cenario, P.ADMIN).get(tela).get_data(as_text=True)
    assert '/delete/' not in html_tec and '/delete/' in html_adm


def test_tecnico_nao_exclui_chamado(hd, cenario):
    r = _cliente(hd, cenario, P.TECNICO).post(f'/delete/{cenario["id"]}', data={'_csrf': 'tok'})
    assert r.status_code == 403
    assert hd.chamado(cenario['id']) is not None


def test_sessao_caida_em_post_volta_para_a_lista_e_nao_para_o_post(hd):
    cli = hd.cliente()
    with cli.session_transaction() as s:
        s['_csrf'] = 'tok'
    r = cli.post('/status/1', data={'_csrf': 'tok', 'status': 'Concluído'})
    assert r.status_code == 302 and r.location.endswith('/login')
    r = cli.get('/admin/ranking?dias=30')
    assert 'proximo=/admin/ranking?dias%3D30' in r.location


def test_menu_da_ti_segue_a_matriz(hd):
    gestor = hd.entrar_como('gi', P.GESTOR)
    html = gestor.cliente.get('/admin/minha-senha').get_data(as_text=True)
    assert '/admin/equipamentos' not in html and '/admin/ranking' not in html and 'href="/admin"' not in html
