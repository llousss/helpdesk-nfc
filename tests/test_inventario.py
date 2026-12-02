"""Inventário completo (fase 03): compra/vida útil, movimentação, anexos, preventiva, suprimentos e alertas."""
import io
from datetime import date, timedelta

import pytest
from conftest import JPEG

from helpdesk.db.repositorios import inventario as repo
from helpdesk.servicos import equipamentos as eqs
from helpdesk.servicos import inventario as inv
from helpdesk.servicos.auditoria import Ator

ADMIN = Ator('admin', 'admin', '127.0.0.1', 'Admin')
PDF = b'%PDF-1.4\n%teste\n'


@pytest.fixture
def eq(hd):
    tok = hd.entrar()
    return tok, hd.cadastrar(tok)


# ---------------------------------------------------------------- campos de compra

def test_custo_e_datas():
    assert inv.interpretar_custo('R$ 1.234,56') == (123456, None)
    assert inv.interpretar_custo('1234.5') == (123450, None)
    assert inv.interpretar_custo('1.234') == (123400, None)
    assert inv.interpretar_custo('') == (None, None)
    assert inv.interpretar_custo('abc')[1]
    assert inv.interpretar_custo('99999999999')[1]
    assert inv.reais(123456) == 'R$ 1.234,56' and inv.reais(5, simbolo=False) == '0,05' and inv.reais(None) == ''
    assert inv.somar_meses(date(2024, 1, 31), 1) == date(2024, 2, 29)
    assert inv.fim_vida_util({'data_compra': '2024-03-15', 'vida_util_meses': 60}) == date(2029, 3, 15)
    assert inv.fim_vida_util({'data_compra': None, 'vida_util_meses': 60}) is None
    dados, erros = inv.validar_extras({'vida_util_meses': '0', 'data_compra': '01/01/2999', 'custo': 'x'},
                                      eqs.interpretar_data)
    assert len(erros) == 3


def test_formulario_grava_compra_e_ficha_mostra(hd, eq):
    tok, cod = eq
    r = hd.c.post(f'/admin/equipamentos/{cod}/editar', data={
        '_csrf': tok, 'tipo': 'impressora', 'nome': 'Impressora Brother', 'setor': 'Faturamento',
        'patrimonio': 'PAT-9', 'fornecedor': 'Kalunga', 'nota_fiscal': '4587', 'custo': '2.399,90',
        'data_compra': '2020-01-10', 'vida_util_meses': '36'})
    assert r.status_code == 302
    e = hd.equipamento(cod)
    assert (e['patrimonio'], e['custo_centavos'], e['data_compra'], e['vida_util_meses']) == \
        ('PAT-9', 239990, '2020-01-10', 36)
    html = hd.c.get(f'/admin/equipamentos/{cod}').get_data(as_text=True)
    assert 'R$ 2.399,90' in html and 'acabou em' in html and '10/01/2023' in html
    form = hd.c.get(f'/admin/equipamentos/{cod}/editar').get_data(as_text=True)
    assert 'value="2.399,90"' in form


def test_movimentacao_ao_trocar_setor(hd, eq):
    tok, cod = eq
    hd.c.post(f'/admin/equipamentos/{cod}/editar', data={'_csrf': tok, 'tipo': 'impressora', 'nome': 'Impressora',
                                                          'setor': 'Armazém', 'local': '2º andar',
                                                          'responsavel': 'Bia'})
    with hd.conexao() as conn:
        movs = {m['campo']: (m['de'], m['para']) for m in repo.movimentos(conn, cod)}
    assert movs == {'setor': ('Faturamento', 'Armazém'), 'responsavel': (None, 'Bia')}  # local não mudou
    assert 'Faturamento' in hd.c.get(f'/admin/equipamentos/{cod}').get_data(as_text=True)


def test_csv_importa_compra_e_registra_movimento(hd, eq):
    tok, cod = eq
    texto = f'codigo;tipo;nome;setor;custo;data de compra;vida util\n{cod};Impressora;Imp;RH;1.500,00;15/03/2024;60\n'
    with hd.conexao() as conn:
        previa, _ = eqs.analisar_importacao(conn, texto)
        assert previa[0]['acao'] == 'atualiza'
        eqs.importar(conn, ADMIN, previa)
        assert [(m['campo'], m['para']) for m in repo.movimentos(conn, cod)] == [('setor', 'RH')]
    e = hd.equipamento(cod)
    assert (e['custo_centavos'], e['data_compra'], e['vida_util_meses']) == (150000, '2024-03-15', 60)
    csv_txt = hd.c.get('/admin/equipamentos/exportar.csv').get_data(as_text=True)
    assert 'custo;data_compra;vida_util_meses' in csv_txt.splitlines()[0] and '1.500,00;15/03/2024;60' in csv_txt
    assert 'patrimonio' in eqs.modelo_csv().splitlines()[0]


# ---------------------------------------------------------------- anexos

def test_anexo_pdf_e_imagem_validos_e_invalido_recusado(hd, eq):
    tok, cod = eq
    r = hd.c.post(f'/admin/equipamentos/{cod}/anexos', data={
        '_csrf': tok, 'arquivos[]': [(io.BytesIO(PDF), 'nf.pdf'), (io.BytesIO(JPEG), 'foto.jpg')]},
        content_type='multipart/form-data')
    assert r.status_code == 302
    with hd.conexao() as conn:
        lista = repo.anexos(conn, cod)
    assert sorted(a['tipo'] for a in lista) == ['imagem', 'pdf']
    pdf = next(a for a in lista if a['tipo'] == 'pdf')
    r = hd.c.get(f'/admin/equipamentos/{cod}/anexos/{pdf["id"]}')
    assert r.status_code == 200 and r.data == PDF
    assert 'attachment' in r.headers['Content-Disposition'] and r.mimetype == 'application/pdf'
    # conteúdo que não é PDF nem imagem (extensão não engana): nada é gravado
    r = hd.c.post(f'/admin/equipamentos/{cod}/anexos', data={
        '_csrf': tok, 'arquivos[]': [(io.BytesIO(b'<script>x</script>'), 'nf.pdf')]},
        content_type='multipart/form-data')
    with hd.conexao() as conn:
        assert len(repo.anexos(conn, cod)) == 2
    assert 'não é PDF nem imagem' in hd.c.get(r.location).get_data(as_text=True)
    # excluir é lógico e some da ficha
    hd.c.post(f'/admin/equipamentos/{cod}/anexos/{pdf["id"]}/excluir', data={'_csrf': tok})
    assert hd.c.get(f'/admin/equipamentos/{cod}/anexos/{pdf["id"]}').status_code == 404
    assert [r['acao'] for r in hd.auditoria() if r['acao'].startswith('equipamento.anexo')] == \
        ['equipamento.anexo', 'equipamento.anexo', 'equipamento.anexo_excluir']


def test_anexo_de_outro_equipamento_nao_abre(hd, eq):
    tok, cod = eq
    outro = hd.cadastrar(tok, nome='Outra')
    hd.c.post(f'/admin/equipamentos/{cod}/anexos', data={'_csrf': tok, 'arquivos[]': [(io.BytesIO(PDF), 'nf.pdf')]},
              content_type='multipart/form-data')
    assert hd.c.get(f'/admin/equipamentos/{outro}/anexos/1').status_code == 404


# ---------------------------------------------------------------- preventiva

def test_preventiva_vencimento_registrar_e_alerta_sem_repetir(hd, eq):
    tok, cod = eq
    hoje = date.today()
    ultima = (hoje - timedelta(days=85)).isoformat()  # a cada 90 dias: vence em 5 dias
    r = hd.c.post(f'/admin/equipamentos/{cod}/manutencao', data={'_csrf': tok, 'descricao': 'Limpeza',
                                                                 'intervalo_dias': '90', 'ultima_em': ultima})
    assert r.status_code == 302
    with hd.conexao() as conn:
        p = inv.planos_do_equipamento(conn, cod)[0]
        assert (p['situacao'], p['dias']) == ('vence', 5)
        assert len(inv.alertas_pendentes(conn)) == 1
        assert inv.alertas_pendentes(conn) == []  # não repete
        # passou da data: avisa de novo, uma vez
        linhas = inv.alertas_pendentes(conn, hoje=hoje + timedelta(days=6))
        assert len(linhas) == 1 and 'ATRASADA' in linhas[0]
        dia_do_alerta = (hoje + timedelta(days=6)).isoformat()  # como se o aviso tivesse saído naquele dia
        conn.execute('UPDATE manutencao_planos SET alertado_em = ?', (dia_do_alerta + ' 08:00:00',))
        assert inv.alertas_pendentes(conn, hoje=hoje + timedelta(days=7)) == []
        assert inv.preventivas_pendentes(conn)[0]['id'] == p['id']
    html = hd.c.get(f'/admin/equipamentos/{cod}').get_data(as_text=True)
    assert 'vence em 5 dias' in html
    hd.c.post(f'/admin/manutencao/{p["id"]}/feita', data={'_csrf': tok, 'nota': 'rolo trocado'})
    with hd.conexao() as conn:
        p = inv.planos_do_equipamento(conn, cod)[0]
        assert (p['situacao'], p['ultima_em'], p['alertado_em']) == ('em_dia', hoje.isoformat(), None)
        assert repo.registros(conn, cod)[0]['nota'] == 'rolo trocado'
    hd.c.post(f'/admin/manutencao/{p["id"]}/desativar', data={'_csrf': tok})
    with hd.conexao() as conn:
        assert inv.planos_do_equipamento(conn, cod) == []


def test_preventiva_validacao(hd, eq):
    tok, cod = eq
    r = hd.c.post(f'/admin/equipamentos/{cod}/manutencao', data={'_csrf': tok, 'descricao': 'x'})
    assert r.status_code == 302 and 'Diga o que fazer' in hd.c.get(r.location).get_data(as_text=True)
    with hd.conexao() as conn:
        with pytest.raises(inv.Erro):
            inv.criar_plano(conn, ADMIN, cod, {'descricao': 'Limpeza', 'intervalo_dias': '0'})
        with pytest.raises(inv.Erro):
            inv.registrar_feita(conn, ADMIN, 999)


# ---------------------------------------------------------------- suprimentos

def test_suprimentos_estoque_consumo_e_alerta(hd, eq):
    tok, cod = eq
    hd.c.post('/admin/suprimentos', data={'_csrf': tok, 'nome': 'Toner TN-3472', 'estoque': '3', 'minimo': '1'})
    with hd.conexao() as conn:
        sid = repo.suprimentos(conn)[0]['id']
    r = hd.c.post(f'/admin/suprimentos/{sid}/movimento', data={'_csrf': tok, 'tipo': 'saida', 'quantidade': '1',
                                                               'equipamento': cod})
    assert r.status_code == 302
    hd.c.post(f'/admin/equipamentos/{cod}/troca-suprimento', data={'_csrf': tok, 'suprimento': sid,
                                                                   'quantidade': '1'})
    with hd.conexao() as conn:
        s = repo.suprimento(conn, sid)
        assert s['estoque'] == 1 and inv.estoque_baixo(s)
        assert [(c['codigo'], c['total']) for c in inv.consumo(conn, 90)] == [(cod, 2)]
        assert len(inv.alertas_pendentes(conn)) == 1 and inv.alertas_pendentes(conn) == []
    # mais do que tem: recusa sem mexer no estoque
    r = hd.c.post(f'/admin/suprimentos/{sid}/movimento', data={'_csrf': tok, 'tipo': 'saida', 'quantidade': '5'})
    assert 'Só há 1' in hd.c.get(r.location).get_data(as_text=True)
    # reabastece: sai do alerta e volta a avisar na próxima queda
    hd.c.post(f'/admin/suprimentos/{sid}/movimento', data={'_csrf': tok, 'tipo': 'entrada', 'quantidade': '4'})
    with hd.conexao() as conn:
        assert repo.suprimento(conn, sid)['alertado_em'] is None
    html = hd.c.get('/admin/suprimentos').get_data(as_text=True)
    assert 'Toner TN-3472' in html and 'Consumo por impressora' in html
    ficha = hd.c.get(f'/admin/equipamentos/{cod}').get_data(as_text=True)
    assert '2 un' in ficha
    hd.c.post(f'/admin/suprimentos/{sid}/editar', data={'_csrf': tok, 'nome': 'Toner X', 'minimo': '2',
                                                        'unidade': 'cx'})
    with hd.conexao() as conn:
        s = repo.suprimento(conn, sid)
    assert (s['nome'], s['minimo'], s['unidade'], s['ativo']) == ('Toner X', 2, 'cx', 0)  # desmarcou "Em uso"
    acoes = [r['acao'] for r in hd.auditoria() if r['acao'].startswith('suprimento.')]
    assert acoes[0] == 'suprimento.criar' and 'suprimento.editar' in acoes


def test_post_vazio_nao_quebra(hd, eq):
    tok, cod = eq
    for url in ('/admin/suprimentos', '/admin/suprimentos/1/movimento', '/admin/suprimentos/1/editar',
                f'/admin/equipamentos/{cod}/anexos', f'/admin/equipamentos/{cod}/manutencao',
                f'/admin/equipamentos/{cod}/troca-suprimento', '/admin/manutencao/1/feita'):
        assert hd.c.post(url, data={'_csrf': tok}).status_code in (302, 400, 404), url


# ---------------------------------------------------------------- permissões

def test_anonimo_e_colaborador_nao_entram(hd, eq):
    _, cod = eq
    colab = hd.colaborador('ana@empresa.exemplo')
    anon = hd.cliente()
    with anon.session_transaction() as sess:
        sess['_csrf'] = 'tok'
    for cli, tok in ((anon, 'tok'), (colab.cliente, colab.token)):
        assert '/login' in cli.get('/admin/suprimentos').location
        assert '/login' in cli.get(f'/admin/equipamentos/{cod}').location
        r = cli.post('/admin/suprimentos', data={'_csrf': tok, 'nome': 'Toner'})
        assert r.status_code == 302 and '/login' in r.location
    with hd.conexao() as conn:
        assert repo.suprimentos(conn) == []


def test_tecnico_gerencia_suprimentos(hd, eq):
    tec = hd.entrar_como('tec', 'tecnico')
    r = tec.cliente.post('/admin/suprimentos', data={'_csrf': tec.token, 'nome': 'Papel A4', 'estoque': '10'})
    assert r.status_code == 302
    assert 'Suprimentos' in tec.cliente.get('/admin/suprimentos').get_data(as_text=True)
