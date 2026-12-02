"""Grupos/filas da equipe (fase 04): tela do administrador, grupo do chamado, filtro e visão "Meus grupos",
ações em massa, auditoria, ao vivo e permissões."""
import json

import pytest

from helpdesk.seguranca import permissoes as P


def _abrir(hd, descricao='Impressora não imprime', email='ana@empresa.exemplo'):
    r = hd.cliente().post('/abrir-chamado', data={'nome': 'Ana', 'email': email, 'descricao': descricao},
                          content_type='multipart/form-data')
    assert r.status_code in (200, 302), r.data[:300]
    hd.resetar_limitador()
    return hd.ultimo_id()


@pytest.fixture
def adm(hd):
    return hd.entrar_como('adm', P.ADMIN, 'Bia Admin')


@pytest.fixture
def tec(hd):
    return hd.entrar_como('tec', P.TECNICO, 'Carlos Lima')


def _post(cli, url, tok, **dados):
    return cli.post(url, data={'_csrf': tok, **dados})


def _grupo_id(hd, nome):
    with hd.conexao() as conn:
        return conn.execute('SELECT id FROM grupos WHERE nome = ?', (nome,)).fetchone()[0]


def _criar(hd, adm, nome, membros=()):
    r = _post(adm.cliente, '/admin/grupos', adm.token, acao='criar', nome=nome, descricao='rede e servidores')
    assert r.status_code == 302, r.data[:300]
    gid = _grupo_id(hd, nome)
    if membros:
        r = adm.cliente.post('/admin/grupos', data={'_csrf': adm.token, 'acao': 'membros', 'grupo_id': gid,
                                                    'membros': list(membros)})
        assert r.status_code == 302
    return gid


# ---------------------------------------------------------------- tela do administrador

def test_admin_cria_renomeia_membros_e_desativa_tudo_auditado(hd, adm, tec):
    gid = _criar(hd, adm, 'Infra', ['tec'])
    html = adm.cliente.get('/admin/grupos').get_data(as_text=True)
    assert 'Infra' in html and 'Carlos Lima' in html and 'rede e servidores' in html

    # nome repetido (sem diferenciar maiúsculas) é recusado
    _post(adm.cliente, '/admin/grupos', adm.token, acao='criar', nome='infra')
    with hd.conexao() as conn:
        assert conn.execute('SELECT COUNT(*) FROM grupos').fetchone()[0] == 1

    _post(adm.cliente, '/admin/grupos', adm.token, acao='alterar', grupo_id=gid, nome='Infraestrutura',
          descricao='rede')
    # membro que não é do TI ativa é recusado
    adm.cliente.post('/admin/grupos', data={'_csrf': adm.token, 'acao': 'membros', 'grupo_id': gid,
                                            'membros': ['tec', 'invasor']})
    with hd.conexao() as conn:
        assert [r[0] for r in conn.execute('SELECT login FROM grupo_membros WHERE grupo_id = ?', (gid,))] == ['tec']
    _post(adm.cliente, '/admin/grupos', adm.token, acao='desativar', grupo_id=gid)
    with hd.conexao() as conn:
        g = conn.execute('SELECT * FROM grupos WHERE id = ?', (gid,)).fetchone()
    assert g['nome'] == 'Infraestrutura' and g['ativo'] == 0

    acoes = [r['acao'] for r in hd.auditoria() if r['acao'].startswith('grupo.')]
    assert acoes == ['grupo.criar', 'grupo.membros', 'grupo.alterar', 'grupo.alterar']
    renomear = [r for r in hd.auditoria('grupo.alterar')][0]
    assert json.loads(renomear['antes'])['nome'] == 'Infra' and json.loads(renomear['depois'])['nome'] == 'Infraestrutura'


def test_tela_de_grupos_so_para_administrador(hd, tec):
    assert tec.cliente.get('/admin/grupos').status_code == 403
    assert _post(tec.cliente, '/admin/grupos', tec.token, acao='criar', nome='X').status_code == 403
    assert hd.cliente().get('/admin/grupos').status_code == 302  # sem login: vai para o login


def test_post_sem_csrf_e_recusado(hd, adm):
    assert adm.cliente.post('/admin/grupos', data={'acao': 'criar', 'nome': 'Infra'}).status_code == 400


# ---------------------------------------------------------------- grupo do chamado e fila

def test_grupo_do_chamado_fila_filtro_e_meus_grupos(hd, adm, tec):
    infra = _criar(hd, adm, 'Infra', ['tec'])
    sistemas = _criar(hd, adm, 'Sistemas', ['adm'])
    a = _abrir(hd)
    b = _abrir(hd, 'ERP não abre', email='bia@empresa.exemplo')
    c = _abrir(hd, 'Mouse quebrado', email='caio@empresa.exemplo')

    with hd.conexao() as conn:
        antes = conn.execute('SELECT MAX(id) FROM eventos_ti').fetchone()[0]
    r = _post(tec.cliente, f'/admin/chamado/{a}/grupo', tec.token, grupo_id=infra)
    assert r.status_code == 302
    _post(tec.cliente, f'/admin/chamado/{b}/grupo', tec.token, grupo_id=sistemas)
    assert hd.chamado(a)['grupo_id'] == infra and hd.chamado(b)['grupo_id'] == sistemas
    with hd.conexao() as conn:  # mudar o grupo avisa a fila ao vivo
        assert conn.execute("SELECT COUNT(*) FROM eventos_ti WHERE id > ? AND tipo = 'mudou' AND chamado_id = ?",
                            (antes, a)).fetchone()[0] >= 1
    aud = hd.auditoria('chamado.grupo')
    assert [(r['alvo_id'], json.loads(r['depois'])['grupo']) for r in aud] == [(str(a), 'Infra'), (str(b), 'Sistemas')]

    tela = tec.cliente.get(f'/admin/chamado/{a}').get_data(as_text=True)
    assert 'Infra' in tela and 'Mudar grupo' in tela

    html = tec.cliente.get(f'/admin?grupo={infra}').get_data(as_text=True)
    assert f'>#{a}<' in html and f'>#{b}<' not in html and f'>#{c}<' not in html
    html = tec.cliente.get('/admin?grupo=_nenhum').get_data(as_text=True)
    assert f'>#{c}<' in html and f'>#{a}<' not in html
    html = tec.cliente.get('/admin?grupo=999').get_data(as_text=True)  # grupo inexistente: filtro ignorado
    assert f'>#{a}<' in html and f'>#{c}<' in html

    html = tec.cliente.get('/admin?visao=meus_grupos').get_data(as_text=True)
    assert f'>#{a}<' in html and f'>#{b}<' not in html and f'>#{c}<' not in html
    parcial = tec.cliente.get('/admin?parcial=1').get_data(as_text=True)
    cont = json.loads(parcial.split("data-contagens='")[1].split("'")[0])
    assert cont['meus_grupos'] == 1

    # tirar do grupo
    _post(tec.cliente, f'/admin/chamado/{a}/grupo', tec.token, grupo_id='')
    assert hd.chamado(a)['grupo_id'] is None


def test_grupo_desativado_nao_aceita_chamados_e_sai_de_meus_grupos(hd, adm, tec):
    infra = _criar(hd, adm, 'Infra', ['tec'])
    a = _abrir(hd)
    _post(tec.cliente, f'/admin/chamado/{a}/grupo', tec.token, grupo_id=infra)
    _post(adm.cliente, '/admin/grupos', adm.token, acao='desativar', grupo_id=infra)
    b = _abrir(hd, 'Outro')
    _post(tec.cliente, f'/admin/chamado/{b}/grupo', tec.token, grupo_id=infra)
    assert hd.chamado(b)['grupo_id'] is None  # recusado
    assert hd.chamado(a)['grupo_id'] == infra  # o antigo continua
    html = tec.cliente.get('/admin?visao=meus_grupos').get_data(as_text=True)
    assert f'>#{a}<' not in html and 'nenhum grupo' in html


def test_grupo_em_massa_e_filtro_salvo(hd, adm, tec):
    infra = _criar(hd, adm, 'Infra')
    a, b = _abrir(hd), _abrir(hd, 'Sem rede', email='bia@empresa.exemplo')
    r = tec.cliente.post('/admin/fila/massa', data={'_csrf': tec.token, 'acao': 'grupo', 'ids': [a, b],
                                                    'grupo_id': infra}, headers={'X-HD-Fetch': '1'})
    assert r.status_code == 200 and r.get_json()['ok'], r.data
    assert hd.chamado(a)['grupo_id'] == infra and hd.chamado(b)['grupo_id'] == infra
    _post(tec.cliente, '/admin/filtros', tec.token, nome='Infra', consulta=f'grupo={infra}&x=1')
    with hd.conexao() as conn:
        assert conn.execute("SELECT consulta FROM filtros_salvos WHERE login = 'tec'").fetchone()[0] == f'grupo={infra}'


def test_mudar_grupo_exige_permissao_de_atribuir(hd, adm):
    infra = _criar(hd, adm, 'Infra')
    a = _abrir(hd)
    gestor = hd.entrar_como('gi', P.GESTOR)
    assert _post(gestor.cliente, f'/admin/chamado/{a}/grupo', gestor.token, grupo_id=infra).status_code == 403
    assert hd.chamado(a)['grupo_id'] is None
