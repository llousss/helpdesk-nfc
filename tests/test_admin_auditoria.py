"""Tela da auditoria (fase 04): permissão + reautenticação, filtros, detalhe, verificação da cadeia, âncoras e CSV."""
import csv
import io
import re

from helpdesk.servicos import auditoria as A
from helpdesk.servicos.auditoria import PAINEL, Ator


def _gravar(hd, n=3, acao='equipamento.editar', usuario='ana'):
    with hd.conexao() as conn:
        for i in range(n):
            A.auditar(conn, Ator(usuario, 'tecnico', '203.0.113.5'), acao, 'equipamento', f'EQ{i}',
                      {'nome': f'Velho {i}'}, {'nome': f'Novo {i}'})


def _sem_gatilhos(hd):
    with hd.conexao() as conn:
        conn.execute('DROP TRIGGER auditoria_sem_update')
        conn.execute('DROP TRIGGER auditoria_sem_delete')


def test_tecnico_leva_403_e_admin_sem_reautenticar_vai_confirmar(hd):
    tec = hd.entrar_como('tec', 'tecnico')
    assert tec.cliente.get('/admin/auditoria').status_code == 403
    assert tec.cliente.get('/admin/auditoria.csv').status_code == 403
    adm = hd.entrar_como('adm', 'admin')
    for url in ('/admin/auditoria', '/admin/auditoria.csv?acao=login.'):
        r = adm.cliente.get(url)
        assert r.status_code == 302 and '/conta/confirmar' in r.location
    hd.reautenticar(adm.cliente)
    assert adm.cliente.get('/admin/auditoria').status_code == 200


def test_filtros_e_detalhe_antes_depois(hd):
    _gravar(hd, 3)
    _gravar(hd, 1, acao='login.ok', usuario='bia')
    adm = hd.entrar_como('adm', 'admin', reautenticado=True)
    html = adm.cliente.get('/admin/auditoria').get_data(as_text=True)
    assert 'Íntegra' in html and 'Velho 2' in html and 'Novo 2' in html
    html = adm.cliente.get('/admin/auditoria?acao=login.').get_data(as_text=True)
    corpo = html.split('<tbody>')[1]
    assert 'bia' in corpo and 'equipamento.editar' not in corpo
    html = adm.cliente.get('/admin/auditoria?usuario=an').get_data(as_text=True)  # prefixo do login
    assert 'Velho 0' in html and 'login.ok' not in html.split('<tbody>')[1]
    html = adm.cliente.get('/admin/auditoria?alvo_tipo=equipamento&alvo_id=EQ1').get_data(as_text=True)
    assert 'Velho 1' in html and 'Velho 0' not in html
    html = adm.cliente.get('/admin/auditoria?de=2000-01-01&ate=2000-01-02').get_data(as_text=True)
    assert 'Nenhum registro com esses filtros' in html
    # curinga do LIKE digitado pela pessoa não vira "qualquer coisa"
    html = adm.cliente.get('/admin/auditoria?acao=%25').get_data(as_text=True)
    assert 'Nenhum registro com esses filtros' in html


def test_paginacao(hd):
    _gravar(hd, A.POR_PAGINA + 5)
    adm = hd.entrar_como('adm', 'admin', reautenticado=True)
    p1 = adm.cliente.get('/admin/auditoria?acao=equipamento.').get_data(as_text=True)
    p2 = adm.cliente.get('/admin/auditoria?acao=equipamento.&pagina=2').get_data(as_text=True)
    assert 'Página 1 de 2' in p1 and 'Página 2 de 2' in p2
    links = re.findall(r'href="([^"]*pagina=2[^"]*)"', p1)
    assert links and 'acao=equipamento.' in links[0]  # a página seguinte mantém os filtros


def test_cadeia_alterada_mostra_a_partir_de_qual_registro(hd):
    _gravar(hd, 5)
    _sem_gatilhos(hd)
    with hd.conexao() as conn:
        conn.execute("UPDATE auditoria SET depois = '{\"nome\":\"forjado\"}' WHERE id = 3")
    with hd.conexao() as conn:
        v = A.verificar_cadeia(conn)
    assert not v.ok and v.primeiro_id == 3
    assert 'linha 3: conteúdo alterado depois de gravado' in v.problemas  # textos de antes continuam
    adm = hd.entrar_como('adm', 'admin', reautenticado=True)
    html = adm.cliente.get('/admin/auditoria').get_data(as_text=True)
    assert 'Alterada a partir do registro 3' in html and 'desde_id=3' in html


def test_linha_apagada_no_fim_aponta_o_primeiro_id_sumido(hd):
    _gravar(hd, 4)
    _sem_gatilhos(hd)
    with hd.conexao() as conn:
        conn.execute('DELETE FROM auditoria WHERE id >= 3')
        v = A.verificar_cadeia(conn)
    assert v.primeiro_id == 3


def test_ancora_externa_pega_cadeia_recalculada(hd, tmp_path):
    _gravar(hd, 3)
    pasta = tmp_path / 'ancoras'
    with hd.conexao() as conn:
        ancora = A.gravar_ancora(conn, str(pasta))
        assert A.gravar_ancora(conn, str(pasta)) is None  # sem linha nova: não repete
    assert ancora['id'] == 3 and len(A.ler_ancoras(str(pasta))) == 1
    # alguém altera a linha 2 e recalcula a cadeia inteira (sem âncora, passaria)
    _sem_gatilhos(hd)
    with hd.conexao() as conn:
        anterior = A.GENESE
        for r in [dict(x) for x in conn.execute('SELECT * FROM auditoria ORDER BY id')]:
            if r['id'] == 2:
                r['depois'] = '{"nome":"forjado"}'
            r['hash_anterior'] = anterior
            r['hash'] = A.calcular_hash(r)
            conn.execute('UPDATE auditoria SET depois = ?, hash_anterior = ?, hash = ? WHERE id = ?',
                         (r['depois'], r['hash_anterior'], r['hash'], r['id']))
            anterior = r['hash']
    with hd.conexao() as conn:
        assert A.verificar_cadeia(conn).ok  # a cadeia sozinha não vê
        v = A.verificar_cadeia(conn, A.ler_ancoras(str(pasta)))
    assert not v.ok and v.primeiro_id == 3 and 'cadeia recalculada' in v.problemas[0]


def test_ancora_ignora_linha_invalida(tmp_path):
    (tmp_path / A.ARQUIVO_ANCORAS).write_text('{"id": 1, "hash": "abc"}\nlixo\n', encoding='utf-8')
    assert [a['id'] for a in A.ler_ancoras(str(tmp_path))] == [1]


def test_csv_respeita_filtros_neutraliza_formula_e_e_auditado(hd):
    _gravar(hd, 2)
    with hd.conexao() as conn:
        A.auditar(conn, Ator('=cmd|calc', 'anonimo', '1.2.3.4'), 'login.falha', 'usuario', '=cmd|calc')
    adm = hd.entrar_como('adm', 'admin', reautenticado=True)
    r = adm.cliente.get('/admin/auditoria.csv?acao=login.')
    assert r.status_code == 200 and 'attachment' in r.headers['Content-Disposition']
    texto = r.get_data(as_text=True)
    assert texto.startswith('﻿')
    linhas = list(csv.reader(io.StringIO(texto.lstrip('﻿')), delimiter=';'))
    assert linhas[0][0] == 'id' and len(linhas) == 2
    assert linhas[1][2] == "'=cmd|calc"  # fórmula vira texto no Excel
    exp = hd.auditoria('auditoria.exportar')
    assert len(exp) == 1 and exp[0]['usuario'] == 'adm' and '"acao":"login."' in exp[0]['depois']


def test_filtros_de_converte_dia_local_para_utc():
    f = A.filtros_de({'de': '2026-11-10', 'ate': '2026-11-10', 'desde_id': 'x', 'outro': '1'})
    assert f['de_utc'] < f['ate_utc'] and f['desde_id'] is None and 'outro' not in f
    assert A.consulta(f) == {'de': '2026-11-10', 'ate': '2026-11-10'}


def test_painel_aparece_como_ator(hd):
    with hd.conexao() as conn:
        A.auditar(conn, PAINEL, 'equipe.criar', 'usuario', 'zeca')
    adm = hd.entrar_como('adm', 'admin', reautenticado=True)
    assert 'zeca' in adm.cliente.get('/admin/auditoria?alvo_tipo=usuario').get_data(as_text=True)
