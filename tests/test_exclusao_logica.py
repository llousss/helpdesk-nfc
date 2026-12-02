"""Exclusão lógica: o chamado some de todas as telas, mas continua no banco, na auditoria e na pasta."""
import io
import os

from conftest import JPEG

from helpdesk.servicos import chamados as svc
from helpdesk.servicos.auditoria import Ator


def _chamado_com_foto(hd, tok, cod, **kw):
    hd.abrir(hd.cliente(), cod, foto=(io.BytesIO(JPEG), 'f.jpg'), **kw)
    cid = hd.ultimo_id()
    return cid, hd.chamado(cid)['anexos']['imagens'][0]


def test_chamado_excluido_some_das_telas_e_fica_guardado(hd):
    tok = hd.entrar()
    cod = hd.cadastrar(tok)
    cid, arquivo = _chamado_com_foto(hd, tok, cod)
    _chamado_com_foto(hd, tok, cod, problema='Sem toner ou tinta')  # outro chamado do mesmo equipamento
    assert hd.c.get(f'/uploads/{arquivo}').status_code == 200
    assert hd.c.get(f'/download-zip/{cid}').status_code == 200

    r = hd.c.post(f'/delete/{cid}', data={'_csrf': tok, 'volta': '/admin?filtro=abertos'})
    assert r.status_code == 302 and r.location == '/admin?filtro=abertos'

    assert f'>#{cid}<' not in hd.c.get('/admin').get_data(as_text=True)
    assert f'#{cid}' not in hd.cliente().get(f'/e/{cod}').get_data(as_text=True)
    assert f'#{cid}' not in hd.c.get(f'/admin/equipamentos/{cod}').get_data(as_text=True)
    assert hd.c.get(f'/uploads/{arquivo}').status_code == 404
    assert hd.c.get(f'/download-zip/{cid}').status_code == 404
    assert hd.chamado(cid) is None

    guardado = hd.chamado(cid, incluir_excluidos=True)
    assert guardado['excluido_por'] == 'admin' and guardado['excluido_em']
    assert os.path.exists(os.path.join(hd.config.upload_folder, arquivo))  # o arquivo fica (auditoria / desfazer)
    with hd.conexao() as conn:
        assert conn.execute('SELECT excluido_por FROM anexos WHERE arquivo = ?', (arquivo,)).fetchone()[0] == 'admin'


def test_mais_um_em_chamado_excluido_e_recusado(hd):
    tok = hd.entrar()
    cod = hd.cadastrar(tok)
    cid, _ = _chamado_com_foto(hd, tok, cod)
    hd.c.post(f'/delete/{cid}', data={'_csrf': tok})
    r = hd.cliente().post(f'/e/{cod}/mais-um', data={'chamado': cid, 'nome': 'Bia'})
    assert r.status_code == 400
    assert 'não é deste equipamento' in r.get_data(as_text=True)


def test_excluir_de_novo_ou_inexistente_nao_quebra(hd):
    tok = hd.entrar()
    hd.c.post('/abrir-chamado', data={'nome': 'Zé', 'email': 'ze@empresa.exemplo', 'descricao': 'sem rede'})
    assert hd.c.post('/delete/1', data={'_csrf': tok}).status_code == 302
    assert hd.c.post('/delete/1', data={'_csrf': tok}).status_code == 302
    assert hd.c.post('/delete/999', data={'_csrf': tok}).status_code == 302
    assert len(hd.auditoria('chamado.excluir')) == 1


def test_contagens_ignoram_excluidos(hd):
    tok = hd.entrar()
    cod = hd.cadastrar(tok)
    cid, _ = _chamado_com_foto(hd, tok, cod)
    from helpdesk.db.repositorios import chamados as rc
    from helpdesk.db.repositorios import equipamentos as re_
    with hd.conexao() as conn:
        assert rc.resumo(conn)['abertos'] == 1 and re_.listar(conn)[0]['total_chamados'] == 1
    hd.c.post(f'/delete/{cid}', data={'_csrf': tok})
    with hd.conexao() as conn:
        assert rc.resumo(conn)['abertos'] == 0
        assert re_.resumo_inventario(conn)['com_aberto'] == 0
        assert re_.listar(conn)[0]['total_chamados'] == 0
        assert rc.ranking(conn)[0]['total'] == 0


def test_anexo_excluido_some_da_lista_e_do_zip(hd):
    tok = hd.entrar()
    cod = hd.cadastrar(tok)
    cid, arquivo = _chamado_com_foto(hd, tok, cod)
    with hd.conexao() as conn:
        anexo_id = conn.execute('SELECT id FROM anexos WHERE arquivo = ?', (arquivo,)).fetchone()[0]
        svc.excluir_anexo(conn, Ator('admin', 'admin'), anexo_id)
    assert hd.c.get(f'/uploads/{arquivo}').status_code == 404
    assert hd.c.get(f'/download-zip/{cid}').status_code == 404  # era o único anexo
    assert arquivo not in hd.c.get('/admin').get_data(as_text=True)


def test_uploads_so_serve_arquivo_registrado(hd):
    tok = hd.entrar()
    os.makedirs(hd.config.upload_folder, exist_ok=True)
    with open(os.path.join(hd.config.upload_folder, 'solto.txt'), 'w') as f:
        f.write('nao registrado')
    assert hd.c.get('/uploads/solto.txt').status_code == 404
    assert hd.c.get('/uploads/..%5Chelpdesk.db').status_code == 404
    assert tok
