"""Cartaz A4 para os setores (fase 08): quem abre, o que mostra, parâmetros validados e o QR do portal."""
import pytest

from helpdesk.seguranca import permissoes as P
from helpdesk.servicos import etiquetas

URL = 'http://helpdesk.teste'  # URL_ETIQUETAS do conftest


@pytest.fixture
def tec(hd):
    hd.entrar()
    return hd.entrar_como('carlos', P.TECNICO, 'Carlos Lima')


def _html(cli, url='/admin/cartaz'):
    r = cli.get(url)
    assert r.status_code == 200, r.data[:300]
    return r.get_data(as_text=True)


def test_tecnico_e_admin_abrem_o_cartaz(hd, tec):
    for cli in (tec.cliente, hd.c):  # hd.c: o admin logado pelo fixture tec (hd.entrar())
        html = _html(cli)
        assert 'Precisa do TI?' in html and '<svg' in html
        assert URL in html and '>helpdesk.teste<' in html  # endereço por extenso (sem http://) para o PC
        assert 'data-imprimir' in html and 'cartaz.css' in html
        assert 'Meus chamados' in html and 'e-mail' in html
        assert '<script>' not in html  # CSP: nada de script inline


@pytest.mark.parametrize('perfil', [P.GESTOR, 'colaborador'])
def test_gestor_e_colaborador_nao_abrem(hd, perfil):
    hd.entrar()
    u = hd.entrar_como('fulano@empresa.exemplo' if perfil == 'colaborador' else 'fulano', perfil)
    r = u.cliente.get('/admin/cartaz')
    if perfil == 'colaborador':
        assert r.status_code == 302 and '/login' in r.location
    else:
        assert r.status_code == 403


def test_anonimo_vai_para_o_login(hd):
    r = hd.cliente().get('/admin/cartaz?setor=Faturamento')
    assert r.status_code == 302 and '/login' in r.location


def test_parametros_escapados_e_cortados(hd, tec):
    setor = '<script>alert(1)</script>' + 'x' * 100
    html = _html(tec.cliente, '/admin/cartaz?' + '&'.join([
        'setor=' + setor.replace('<', '%3C').replace('>', '%3E'),
        'contato=' + '%3Cb%3Eramal%3C/b%3E%0A2040' + 'y' * 100,
        'tamanho=%22onload%3D1']))
    assert '<script>alert(1)' not in html and '&lt;script&gt;alert(1)&lt;/script&gt;' in html
    assert 'x' * 100 not in html and 'TI — Setor &lt;script&gt;' in html
    assert '<b>ramal</b>' not in html and '&lt;b&gt;ramal&lt;/b&gt; 2040' in html  # quebra de linha vira espaço
    assert 'y' * 100 not in html
    assert 'qr-g' in html and 'onload' not in html  # tamanho inválido cai no padrão


def test_setor_contato_e_tamanho(hd, tec):
    html = _html(tec.cliente, '/admin/cartaz?setor=++Faturamento++&contato=Ramal+2040&tamanho=m')
    assert 'TI — Setor Faturamento' in html and 'Ramal 2040' in html and 'qr-m' in html
    html = _html(tec.cliente)
    assert 'TI — Suporte' in html and 'TI — Setor' not in html


def test_qr_codifica_o_endereco_do_portal(hd, tec):
    html = _html(tec.cliente)
    assert str(etiquetas.qr_url(URL)) in html
    assert str(etiquetas.qr_url(URL)) != str(etiquetas.qr_url(URL + '/e/IMP-001'))
    assert str(etiquetas.qr(URL, 'IMP-001')) == str(etiquetas.qr_url(etiquetas.url_etiqueta(URL, 'IMP-001')))


def test_qr_url_e_o_qr_do_segno():
    segno = pytest.importorskip('segno')
    esperado = segno.make(URL, error='m').svg_inline(scale=1, border=0, omitsize=True, dark='#000000',
                                                      light='#ffffff', svgclass='qr')
    assert str(etiquetas.qr_url(URL)) == esperado


def test_prazo_vem_do_sla_normal(hd, tec):
    with hd.conexao() as conn:
        conn.execute("UPDATE sla_politicas SET resposta_min = 120 WHERE prioridade = 'normal' AND categoria = ''")
    html = _html(tec.cliente)
    assert 'primeira resposta em até 2 horas úteis' in html
    with hd.conexao() as conn:
        conn.execute("DELETE FROM sla_politicas WHERE prioridade = 'normal'")
    html = _html(tec.cliente)
    assert 'primeira resposta em até' not in html and 'responde o quanto antes' in html


def test_horas_uteis():
    from helpdesk.web.ti.cartaz import horas_uteis
    assert horas_uteis(240) == '4 horas úteis'
    assert horas_uteis(60) == '1 hora útil'
    assert horas_uteis(90) == '1 h 30 min úteis'
    assert horas_uteis(45) == '45 minutos úteis'


def test_tela_de_etiquetas_tem_link_para_o_cartaz(hd, tec):
    assert 'href="/admin/cartaz"' in _html(tec.cliente, '/admin/etiquetas')
