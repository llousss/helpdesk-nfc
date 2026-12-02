"""Auditoria somente-inclusão: quem fez o quê, encadeamento por hash e detecção de adulteração."""
import io
import json
import sqlite3

import pytest
from conftest import JPEG

from helpdesk.servicos import auditoria as A
from helpdesk.servicos import chamados as svc


def _cadeia(hd):
    with hd.conexao() as conn:
        return A.verificar_cadeia(conn)


def _sem_gatilhos(hd):
    with hd.conexao() as conn:
        conn.execute('DROP TRIGGER auditoria_sem_update')
        conn.execute('DROP TRIGGER auditoria_sem_delete')


def test_acoes_da_ti_ficam_registradas_com_quem_ip_e_antes_depois(hd):
    tok = hd.entrar()  # primeiro acesso + login ok
    hd.reautenticar(hd.c)  # criar/convidar/senha de outra pessoa pedem confirmação de identidade
    cod = hd.cadastrar(tok)
    hd.c.post(f'/admin/equipamentos/{cod}/editar', data={'_csrf': tok, 'tipo': 'impressora', 'nome': 'Brother 2',
                                                         'setor': 'Faturamento', 'local': '2º andar'})
    hd.c.post(f'/admin/equipamentos/{cod}/ativo', data={'_csrf': tok, 'ativo': '0'})
    hd.c.post('/abrir-chamado', data={'nome': 'Zé', 'email': 'ze@empresa.exemplo', 'descricao': 'sem rede'})
    cid = hd.ultimo_id()
    hd.c.post(f'/status/{cid}', data={'_csrf': tok, 'status': 'Concluído', 'solucao': 'cabo trocado'})
    hd.c.post('/admin/equipe', data={'_csrf': tok, 'acao': 'criar', 'login': 'ana.souza', 'nome': 'Ana Souza',
                                     'perfil': 'tecnico', 'senha': 'girassol azul no telhado',
                                     'senha2': 'girassol azul no telhado'})
    hd.c.post(f'/delete/{cid}', data={'_csrf': tok})

    acoes = [r['acao'] for r in hd.auditoria()]
    # 1º login do administrador: cadastra o app autenticador e só então o login conta como feito
    assert acoes == ['equipe.primeiro_admin', 'seguranca.totp_ativar', 'login.ok', 'equipamento.criar',
                     'equipamento.editar', 'equipamento.desativar', 'chamado.status', 'equipe.criar', 'chamado.excluir']
    status = hd.auditoria('chamado.status')[0]
    assert (status['usuario'], status['papel'], status['ip'], status['alvo_tipo'], status['alvo_id']) == \
        ('admin', 'admin', '127.0.0.1', 'chamado', str(cid))
    assert json.loads(status['antes'])['status'] == 'Pendente'
    assert json.loads(status['depois'])['status'] == 'Concluído'
    assert json.loads(status['depois'])['solucao'] == 'cabo trocado'
    editar = hd.auditoria('equipamento.editar')[0]
    assert json.loads(editar['antes']) == {'nome': 'Impressora Brother'}  # só o que mudou
    assert json.loads(editar['depois']) == {'nome': 'Brother 2'}
    assert _cadeia(hd).ok


def test_login_ok_e_falha_e_senha_nunca_vai_para_a_auditoria(hd):
    tok = hd.entrar()
    hd.reautenticar(hd.c)  # criar/convidar/senha de outra pessoa pedem confirmação de identidade
    hd.c.post('/admin/equipe', data={'_csrf': tok, 'acao': 'criar', 'login': 'ana.souza', 'nome': 'Ana Souza',
                                     'perfil': 'tecnico', 'senha': 'girassol azul no telhado',
                                     'senha2': 'girassol azul no telhado'})
    hd.cliente().post('/login', data={'username': 'ana.souza', 'password': 'errada-123'})
    hd.cliente().post('/login', data={'username': 'ninguem', 'password': 'x'})
    hd.cliente().post('/login', data={'username': 'ana.souza', 'password': 'girassol azul no telhado'})
    hd.c.post('/admin/equipe', data={'_csrf': tok, 'acao': 'senha', 'login': 'ana.souza',
                                     'senha': 'lanterna verde na estrada', 'senha2': 'lanterna verde na estrada'})
    falhas = hd.auditoria('login.falha')
    # login que não existe vai mascarado (pode ser uma senha digitada no campo errado)
    assert [(f['usuario'], f['papel']) for f in falhas] == [('ana.souza', 'anonimo'), ('ni*(7)', 'anonimo')]
    assert [r['usuario'] for r in hd.auditoria('login.ok')] == ['admin', 'ana.souza']
    assert hd.auditoria('equipe.senha')[0]['alvo_id'] == 'ana.souza'
    tudo = json.dumps(hd.auditoria(), ensure_ascii=False)
    for segredo in ('girassol azul no telhado', 'lanterna verde na estrada', 'errada-123', 'pbkdf2', 'scrypt'):
        assert segredo not in tudo


def test_painel_e_linha_de_comando_entram_como_painel(hd):
    hd.contas.criar('bruno', 'Bruno', 'tecnico', 'bicicleta laranja ao sol')
    linha = hd.auditoria('equipe.criar')[0]
    assert (linha['usuario'], linha['papel']) == ('painel', 'painel')


def test_auditoria_nao_aceita_update_nem_delete(hd):
    hd.contas.criar('bruno', 'Bruno', 'tecnico', 'bicicleta laranja ao sol')
    with hd.conexao() as conn:
        with pytest.raises(sqlite3.DatabaseError, match='somente-inclusão'):
            conn.execute("UPDATE auditoria SET usuario = 'outro'")
    with hd.conexao() as conn:
        with pytest.raises(sqlite3.DatabaseError, match='somente-inclusão'):
            conn.execute('DELETE FROM auditoria')
    assert _cadeia(hd).ok


def test_verificador_acusa_linha_alterada(hd):
    for nome in ('ana', 'bia', 'caio'):
        hd.contas.criar(nome, nome.title(), 'tecnico', 'cadeira torta da cozinha')
    _sem_gatilhos(hd)
    with hd.conexao() as conn:
        conn.execute("UPDATE auditoria SET usuario = 'alguem' WHERE id = 2")
    v = _cadeia(hd)
    assert not v.ok and any('linha 2: conteúdo alterado' in p for p in v.problemas)


def test_verificador_acusa_linha_apagada_no_meio_e_no_fim(hd):
    for nome in ('ana', 'bia', 'caio', 'davi'):
        hd.contas.criar(nome, nome.title(), 'tecnico', 'cadeira torta da cozinha')
    _sem_gatilhos(hd)
    with hd.conexao() as conn:
        conn.execute('DELETE FROM auditoria WHERE id = 2')
    v = _cadeia(hd)
    assert not v.ok and any('linhas 2 a 2 sumiram' in p for p in v.problemas)

    with hd.conexao() as conn:
        conn.execute('DELETE FROM auditoria WHERE id >= 3')
    v = _cadeia(hd)
    assert any('sumiram do fim' in p for p in v.problemas)


def test_recalcular_hash_sem_encadear_tambem_e_acusado(hd):
    for nome in ('ana', 'bia'):
        hd.contas.criar(nome, nome.title(), 'tecnico', 'cadeira torta da cozinha')
    _sem_gatilhos(hd)
    with hd.conexao() as conn:  # adulterador "esperto" recalcula o hash da linha 1, mas a 2 aponta para o antigo
        linha = dict(conn.execute('SELECT * FROM auditoria WHERE id = 1').fetchone())
        linha['usuario'] = 'outro'
        conn.execute('UPDATE auditoria SET usuario = ?, hash = ? WHERE id = 1', ('outro', A.calcular_hash(linha)))
    v = _cadeia(hd)
    assert any('linha 2: não encadeia' in p for p in v.problemas)


def test_falha_depois_de_auditar_desfaz_tudo(hd):
    """A auditoria vai na mesma transação: se a operação falha, nem a mudança nem a linha de auditoria ficam."""
    with pytest.raises(RuntimeError):
        with hd.conexao() as conn:
            A.auditar(conn, A.SISTEMA, 'teste.acao', 'x', 1)
            raise RuntimeError('falhou no meio')
    assert hd.auditoria() == []


def test_resumo_corta_texto_longo_e_mascara_sensiveis():
    r = A.resumir({'descricao': 'x' * 500, 'senha': 'abc', 'token_api': 't', 'hash': '', 'lista': list(range(80))})
    assert len(r['descricao']) == A.LIMITE_TEXTO + 1
    assert r['senha'] == '***' and r['token_api'] == '***' and r['hash'] == ''
    assert len(r['lista']) == 50
    assert A.diferenca({'a': 1, 'b': 2}, {'a': 1, 'b': 3}) == ({'b': 2}, {'b': 3})
    with pytest.raises(ValueError):
        A.auditar(None, A.SISTEMA, '')


def test_servico_audita_exclusao_de_anexo(hd):
    hd.entrar()
    tok = hd.token(hd.c)
    cod = hd.cadastrar(tok)
    hd.abrir(hd.cliente(), cod, foto=(io.BytesIO(JPEG), 'f.jpg'))
    cid = hd.ultimo_id()
    with hd.conexao() as conn:
        anexo_id = conn.execute('SELECT id FROM anexos WHERE chamado_id = ?', (cid,)).fetchone()[0]
        assert svc.excluir_anexo(conn, A.Ator('admin', 'admin', '203.0.113.1'), anexo_id)
        assert not svc.excluir_anexo(conn, A.Ator('admin', 'admin', '203.0.113.1'), anexo_id)  # já excluído
    linha = hd.auditoria('anexo.excluir')[0]
    assert linha['ip'] == '203.0.113.1' and json.loads(linha['antes'])['chamado_id'] == cid
    assert _cadeia(hd).ok


def test_comando_verificar(hd, capsys):
    from helpdesk.__main__ import main
    hd.contas.criar('bruno', 'Bruno', 'tecnico', 'bicicleta laranja ao sol')
    assert main(['verificar']) == 0
    saida = json.loads(capsys.readouterr().out)
    assert saida['integridade'] == 'ok' and saida['auditoria'] == 'ok' and saida['auditoria_linhas'] == 1
    _sem_gatilhos(hd)
    with hd.conexao() as conn:
        conn.execute("UPDATE auditoria SET acao = 'outra'")
    assert main(['verificar']) == 1
