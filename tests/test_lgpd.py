"""LGPD (fase 04): exportar e anonimizar os dados de uma pessoa (com reautenticação e motivo) e retenção automática."""
import json

import pytest

from helpdesk.servicos import privacidade

ANA = 'ana.souza@empresa.exemplo'


@pytest.fixture
def adm(hd):
    return hd.entrar_como('adm', 'admin', reautenticado=True)


def _abrir(hd, nome='Ana Souza', email=ANA, descricao='impressora sem toner'):
    hd.cliente().post('/abrir-chamado', data={'nome': nome, 'email': email, 'descricao': descricao})
    return hd.ultimo_id()


@pytest.fixture
def dados_ana(hd):
    """Ana: conta do portal, um chamado com conversa (e uma nota interna) e um +1 no chamado do Beto."""
    hd.colaborador(ANA, 'Ana Souza')
    cid = _abrir(hd)
    beto = _abrir(hd, 'Beto Lima', 'beto@empresa.exemplo', 'sem rede')
    with hd.conexao() as conn:
        conn.execute("INSERT INTO mensagens (chamado_id, tipo, autor, autor_id, texto, criado_em) VALUES "
                     "(?, 'colaborador', 'Ana Souza', ?, 'ainda sem toner', '2026-01-02 10:00:00')", (cid, ANA))
        conn.execute("INSERT INTO mensagens (chamado_id, tipo, autor, autor_id, texto, criado_em) VALUES "
                     "(?, 'nota', 'TI', 'adm', 'NOTA SECRETA DA TI', '2026-01-02 10:05:00')", (cid,))
        conn.execute("INSERT INTO chamado_mais_um (chamado_id, nome, email) VALUES (?, 'Ana Souza', ?)", (beto, ANA))
    return {'id': cid, 'beto': beto}


def _post(adm, **dados):
    return adm.cliente.post('/admin/privacidade', data={'_csrf': adm.token, **dados})


def test_tudo_pede_reautenticacao(hd, dados_ana):
    adm = hd.entrar_como('adm2', 'admin')
    for acao in ('resumo', 'exportar', 'anonimizar', 'retencao'):
        r = _post(adm, acao=acao, email=ANA, motivo='pedido da Ana', confirmacao='ANONIMIZAR', meses='12')
        assert r.status_code == 302 and '/conta/confirmar' in r.location, acao
    assert not [a for a in hd.auditoria() if a['acao'].startswith('lgpd.') or a['acao'] == 'config.retencao']
    assert hd.chamado(dados_ana['id'])['nome'] == 'Ana Souza'


def test_tecnico_nao_entra(hd):
    tec = hd.entrar_como('tec', 'tecnico', reautenticado=True)
    assert tec.cliente.get('/admin/privacidade').status_code == 403
    assert tec.cliente.post('/admin/privacidade', data={'_csrf': tec.token, 'acao': 'resumo',
                                                        'email': ANA}).status_code == 403


def test_tela_abre_e_resumo_conta_sem_expor_na_url(hd, adm, dados_ana):
    assert adm.cliente.get('/admin/privacidade').status_code == 200
    r = _post(adm, acao='resumo', email=ANA.upper())
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and '1 chamado(s), 1 “+1”' in html and 'conta no portal' in html


def test_exportar_exige_motivo_e_traz_os_dados_sem_nota_interna(hd, adm, dados_ana):
    r = _post(adm, acao='exportar', email=ANA, motivo='')
    assert r.status_code == 302 and not hd.auditoria('lgpd.exportar')
    r = _post(adm, acao='exportar', email=ANA, motivo='pedido da própria Ana por e-mail')
    assert r.status_code == 200 and r.mimetype == 'application/json'
    assert 'attachment' in r.headers['Content-Disposition'] and 'ana' not in r.headers['Content-Disposition']
    dados = json.loads(r.data)
    assert dados['email'] == ANA and dados['conta_portal']['nome'] == 'Ana Souza'
    assert [c['id'] for c in dados['chamados']] == [dados_ana['id']]
    assert [m['texto'] for m in dados['mensagens']] == ['ainda sem toner']
    assert 'NOTA SECRETA' not in r.get_data(as_text=True)
    assert [p['chamado_id'] for p in dados['mais_um']] == [dados_ana['beto']]
    aud = hd.auditoria('lgpd.exportar')[-1]
    assert aud['usuario'] == 'adm' and aud['alvo_id'] == ANA
    assert 'pedido da própria Ana' in aud['depois']


def test_anonimizar_a_pedido(hd, adm, dados_ana):
    _post(adm, acao='anonimizar', email=ANA, motivo='pedido da Ana', confirmacao='nao')
    assert hd.chamado(dados_ana['id'])['nome'] == 'Ana Souza'
    r = _post(adm, acao='anonimizar', email=ANA, motivo='pedido da Ana', confirmacao='anonimizar')
    assert r.status_code == 302
    c = hd.chamado(dados_ana['id'])
    assert c['nome'] == 'Anonimizado' and c['email'] == '' and c['anonimizado_em']
    assert c['descricao'] == 'impressora sem toner'  # o chamado continua
    with hd.conexao() as conn:
        assert conn.execute('SELECT COUNT(*) FROM colaboradores WHERE email = ?', (ANA,)).fetchone()[0] == 0
        assert conn.execute('SELECT nome, email FROM chamado_mais_um').fetchone()[:] == ('Anonimizado', None)
        autores = {r[0] for r in conn.execute("SELECT autor FROM mensagens WHERE tipo = 'colaborador'")}
        assert autores == {'Anonimizado'}
        assert conn.execute('SELECT COUNT(*) FROM mensagens WHERE autor_id = ?', (ANA,)).fetchone()[0] == 0
    aud = hd.auditoria('lgpd.anonimizar')[-1]
    assert aud['alvo_id'].startswith('sha256:') and ANA not in json.dumps(aud)
    assert hd.chamado(dados_ana['beto'])['nome'] == 'Beto Lima'
    # de novo: não há mais nada
    _post(adm, acao='anonimizar', email=ANA, motivo='pedido da Ana', confirmacao='ANONIMIZAR')
    assert len(hd.auditoria('lgpd.anonimizar')) == 1


def test_retencao_configurada_e_aplicada(hd, adm, dados_ana):
    _post(adm, acao='retencao', meses='3')  # menos de 6: recusado
    assert not hd.auditoria('config.retencao')
    _post(adm, acao='retencao', meses='12')
    assert hd.auditoria('config.retencao')
    velho, aberto = dados_ana['id'], dados_ana['beto']
    with hd.conexao() as conn:
        conn.execute("UPDATE chamados SET status = 'Concluído', data_conclusao = '2020-01-01 10:00:00', "
                     "fechado_em = '2020-01-02 10:00:00' WHERE id = ?", (velho,))
        conn.execute("UPDATE chamados SET data_hora = '2020-01-01 10:00:00' WHERE id = ?", (aberto,))
    html = adm.cliente.get('/admin/privacidade').get_data(as_text=True)
    assert '1 chamado(s) seriam anonimizados' in html

    from helpdesk import tarefas
    tarefas.rodar_retencao(hd.ext)
    tarefas.rodar_retencao(hd.ext)  # 1x por dia: a 2ª rodada não faz nada
    assert hd.chamado(velho)['nome'] == 'Anonimizado'
    assert hd.chamado(aberto)['nome'] == 'Beto Lima'  # aberto: não mexe (por mais antigo que seja)
    linhas = hd.auditoria('lgpd.retencao')
    assert len(linhas) == 1 and linhas[0]['usuario'] == 'sistema' and '"chamados":1' in linhas[0]['depois']
    with hd.conexao() as conn:
        assert conn.execute("SELECT autor FROM mensagens WHERE tipo = 'colaborador'").fetchone()[0] == 'Anonimizado'
        assert conn.execute("SELECT nome FROM chamado_mais_um").fetchone()[0] == 'Ana Souza'  # +1 em chamado aberto


def test_retencao_desligada_nao_faz_nada(hd, dados_ana):
    with hd.conexao() as conn:
        conn.execute("UPDATE chamados SET status = 'Concluído', fechado_em = '2000-01-01 00:00:00'")
        assert privacidade.aplicar_retencao(conn, 0) == 0
    assert hd.chamado(dados_ana['id'])['nome'] == 'Ana Souza'
