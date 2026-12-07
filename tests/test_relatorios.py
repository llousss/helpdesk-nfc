"""Relatórios do TI (fase 08): cálculo (período, fuso, minutos úteis, SLA, percentil, pico, recorrentes, custo e
troca, consumo), filtros, permissões, exportação auditada, telas e a configuração "custos"."""
import io
import json
import re
import zipfile
from datetime import date

import pytest

from helpdesk.datas import mediana, percentil
from helpdesk.servicos import configuracoes as cfg
from helpdesk.servicos import relatorios as R
from helpdesk.servicos.auditoria import PAINEL

AGORA = '2026-11-11 18:00:00'  # quarta-feira, 15:00 no horário local (−3 h)


# ---------------------------------------------------------------- apoio

def _chamado(hd, data_hora, **campos):
    dados = {'nome': 'Ana', 'email': 'ana@empresa.exemplo', 'descricao': 'Teste', 'status': 'Pendente',
             'data_hora': data_hora, 'prioridade': 'normal'}
    dados.update(campos)
    with hd.conexao() as conn:
        return conn.execute(f'INSERT INTO chamados ({", ".join(dados)}) VALUES ({", ".join("?" * len(dados))})',
                            list(dados.values())).lastrowid


def _equip(hd, codigo, tipo='impressora', setor='Faturamento', **campos):
    dados = {'codigo': codigo, 'tipo': tipo, 'nome': f'{tipo.title()} {codigo}', 'setor': setor, 'ativo': 1}
    dados.update(campos)
    with hd.conexao() as conn:
        conn.execute(f'INSERT INTO equipamentos ({", ".join(dados)}) VALUES ({", ".join("?" * len(dados))})',
                     list(dados.values()))
    return codigo


def _f(hd, args=None, agora=AGORA):
    with hd.conexao() as conn:
        return R.filtros(conn, args or {}, agora=agora)


def _com(hd, funcao, *a, **kw):
    with hd.conexao() as conn:
        return funcao(conn, *a, **kw)


@pytest.fixture
def adm(hd):
    return hd.entrar_como('adm', 'admin', 'Ana Admin', reautenticado=True)


@pytest.fixture
def tec(hd):
    return hd.entrar_como('tec', 'tecnico', 'Beto Técnico')


# ---------------------------------------------------------------- números

def test_percentil_posto_mais_proximo_e_mediana():
    v = list(range(1, 11))
    assert percentil(v, 90) == 9 and percentil(v, 100) == 10 and percentil(v, 50) == 5
    assert percentil([7], 90) == 7 and percentil([], 90) is None and percentil([None, 3], 90) == 3
    assert percentil([1, 2, 3, 4], 90) == 4
    with pytest.raises(ValueError):
        percentil(v, 0)
    assert mediana([1, 2, 3, 4]) == 2.5
    e = R.estatistica([10, 20, 30, None])
    assert e == {'n': 3, 'mediana': 20, 'p90': 30, 'media': 20, 'poucos': True}
    assert R.estatistica([])['mediana'] is None


def test_textos_e_variacao():
    assert R.texto_uteis(45) == '45 min' and R.texto_uteis(800) == '13 h 20' and R.texto_uteis(None) == '—'
    assert R.reais(126000) == 'R$ 1.260' and R.reais(123456, True) == 'R$ 1.234,56' and R.reais(None) == '—'
    assert R.numero(1234) == '1.234' and R.numero(4.5) == '4,5' and R.numero(None) == '—'
    v = R.variacao(46, 41)
    assert v['texto'] == '▲ 12% (era 41)' and v['avaliacao'] is None
    v = R.variacao(120, 60, 'menor_melhor', R.texto_uteis)
    assert v['texto'] == '▲ 100% (era 1 h)' and v['avaliacao'] == 'pior' and 'pior' in v['leitor']
    assert R.variacao(80, 90, 'maior_melhor', R.texto_pct, pontos=True)['texto'] == '▼ 10 p.p. (era 90%)'
    assert R.variacao(80, 90, 'maior_melhor', pontos=True)['avaliacao'] == 'pior'
    assert R.variacao(5, 0)['texto'] == '▲ (era 0)'
    assert R.variacao(3, 3)['texto'].startswith('= igual')
    assert R.variacao(None, 3)['texto'] == 'sem comparação'


# ---------------------------------------------------------------- período e filtros

def test_periodo_atalho_e_anterior(hd):
    f = _f(hd, {'dias': '7'})
    p = f['periodo']
    assert (p.de, p.ate, p.dias, p.atalho) == (date(2026, 11, 5), date(2026, 11, 11), 7, 7)
    assert p.inicio == '2026-11-05 03:00:00' and p.fim == '2026-11-12 03:00:00'  # meia-noite local em UTC
    a = p.anterior()
    assert (a.de, a.ate, a.dias) == (date(2026, 10, 29), date(2026, 11, 4), 7) and a.fim == p.inicio
    assert R.consulta(f) == {'dias': 7} and R.consulta(_f(hd)) == {}
    assert _f(hd, {'dias': '9999'})['periodo'].dias == 30  # atalho inválido: padrão


def test_periodo_datas_trocadas_limite_e_futuro(hd):
    p = _f(hd, {'de': '2026-11-10', 'ate': '2026-11-01'})['periodo']
    assert (p.de, p.ate, p.atalho) == (date(2026, 11, 1), date(2026, 11, 10), None)
    assert R.consulta({'periodo': p}) == {'de': '2026-11-01', 'ate': '2026-11-10'}
    p = _f(hd, {'de': '2020-01-01', 'ate': '2026-11-11'})['periodo']
    assert p.dias == R.MAX_DIAS  # no máximo 2 anos
    p = _f(hd, {'de': '2026-11-01', 'ate': '2027-05-01'})['periodo']
    assert p.ate == date(2026, 11, 11)  # nunca depois de hoje
    p = _f(hd, {'de': 'lixo', 'ate': '2026-13-45'})['periodo']
    assert p.atalho == 30
    # atalho válido vale mais que datas que vieram junto (o select do período troca e o formulário reenvia as datas)
    assert _f(hd, {'dias': '90', 'de': '2026-11-01', 'ate': '2026-11-02'})['periodo'].atalho == 90


def test_filtros_setor_e_categoria_invalidos_caem_no_padrao(hd):
    _equip(hd, 'TI-0001', setor='Armazém')
    f = _f(hd, {'setor': 'Armazém', 'categoria': 'impressora'})
    assert f['setor'] == 'Armazém' and f['categoria'] == 'impressora' and 'Armazém' in f['setores']
    f = _f(hd, {'setor': "x' OR 1=1 --", 'categoria': 'nao-existe'})
    assert f['setor'] == '' and f['categoria'] == ''


def test_datas_perto_do_ano_1_nao_derrubam_a_tela(hd, adm):
    """Revisão de segurança: de/ate em 0001-01-xx estouravam date (OverflowError, erro 500) no período anterior."""
    for args in ({'ate': '0001-01-05'}, {'de': '0001-01-01', 'ate': '0001-01-01'}, {'de': '0001-01-01'}):
        p = _f(hd, args)['periodo']
        p.anterior()
        assert p.de >= R.DATA_MINIMA
    assert adm.cliente.get('/admin/relatorios/desempenho?de=0001-01-01&ate=0001-01-01').status_code == 200
    assert adm.cliente.get('/admin/relatorios/serie.csv?ate=0001-01-05').status_code == 200


def test_tecnico_nao_exporta_nenhuma_tabela_restrita(tec):
    """Revisão de segurança: toda tabela `restrita` (carga, comentários, custo e consumo) dá 403 ao técnico."""
    restritas = [k for k, t in R.TABELAS.items() if t.restrita]
    assert {'por_tecnico', 'comentarios', 'custo_equipamentos', 'consumo_suprimento', 'consumo_equipamento'} <= set(restritas)
    for chave in restritas:
        for formato in ('csv', 'xlsx'):
            assert tec.cliente.get(f'/admin/relatorios/{chave}.{formato}').status_code == 403


def test_fuso_local_na_virada_do_dia(hd):
    # 02:00 UTC do dia 12 = 23:00 do dia 11 no horário local
    assert R.hoje_local('2026-11-12 02:00:00') == date(2026, 11, 11)
    _chamado(hd, '2026-11-12 02:30:00')  # ainda é "hoje" (11/11) às 23:59 local
    _chamado(hd, '2026-11-11 02:30:00')  # 10/11 local: não é de hoje
    d = _com(hd, R.hoje, {'setor': '', 'categoria': ''}, agora='2026-11-12 02:59:00')
    abertos_hoje = next(k for k in d['kpis'] if k['rotulo'] == 'Abertos hoje')
    assert abertos_hoje['valor'] == '1' and abertos_hoje['fila']['de'] == '2026-11-11'
    idade = {r['chave']: r['n'] for r in d['tabelas']['hoje_idade']}
    assert idade['hoje'] == 1 and idade['1-3'] == 1


# ---------------------------------------------------------------- desempenho

def _par_com_pausa(hd, prioridade):
    """Aberto seg 08:00 local, 1ª resposta 09:00, aguardando colaborador 11:00-13:00 (60 min úteis, o almoço não
    conta) e concluído 17:00: resposta 60 min úteis, resolução 480 - 60 = 420."""
    cid = _chamado(hd, '2026-11-09 11:00:00', status='Concluído', prioridade=prioridade,
                   primeira_resposta_em='2026-11-09 12:00:00', data_conclusao='2026-11-09 20:00:00', responsavel='tec')
    with hd.conexao() as conn:
        conn.execute("INSERT INTO sla_pausas (chamado_id, inicio, fim, motivo) VALUES (?, '2026-11-09 14:00:00', "
                     "'2026-11-09 16:00:00', 'Aguardando Colaborador')", (cid,))
        conn.execute("INSERT INTO sla_pausas (chamado_id, inicio, motivo) VALUES (?, '2026-11-09 20:00:00', "
                     "'Concluído')", (cid,))
    return cid


def test_minutos_uteis_com_pausa_e_sla_cumprido_ou_violado(hd, tec):
    normal, critico = _par_com_pausa(hd, 'normal'), _par_com_pausa(hd, 'critica')
    with hd.conexao() as conn:
        lista = R.anotar_tempos(conn, R.repo.abertos_no_periodo(conn, {}, '2026-11-01 00:00:00', '2026-11-12 00:00:00'),
                                agora=AGORA)
    t = {c['id']: c for c in lista}
    assert t[normal]['_resp'] == 60 and t[normal]['_resol'] == 420
    assert t[normal]['_sla']['resolucao']['estado'] == 'cumprido'
    assert t[critico]['_sla']['resolucao']['estado'] == 'violado'  # crítica: 240 min úteis
    assert R.cumprimento(lista, 'resolucao') == {'n': 2, 'no_prazo': 1, 'pct': 50}
    d = _com(hd, R.desempenho, _f(hd), ver_tudo=True, agora=AGORA)
    assert d['atual']['resolucao']['mediana'] == 420 and d['atual']['resolucao']['poucos']
    assert d['atual']['sla_resolucao']['pct'] == 50
    prio = {r['chave']: r for r in d['tabelas']['por_prioridade']}
    assert prio['critica']['sla_resolucao_pct'] == 0 and prio['normal']['mediana_resolucao_min'] == 420
    carga = d['tabelas']['por_tecnico']
    assert [r['tecnico'] for r in carga] == sorted((r['tecnico'] for r in carga), key=str.casefold)
    beto = next(r for r in carga if r['login'] == 'tec')
    assert beto['resolvidos'] == 2 and beto['mediana_resolucao_min'] == 420


def test_sem_politica_usa_minutos_uteis_menos_pausas(hd):
    cid = _par_com_pausa(hd, 'baixa')
    with hd.conexao() as conn:
        conn.execute("DELETE FROM sla_politicas WHERE prioridade = 'baixa'")
        c = R.anotar_tempos(conn, R.repo.abertos_no_periodo(conn, {}, '2026-11-01 00:00:00', '2026-11-12 00:00:00'),
                            agora=AGORA)[0]
    assert c['id'] == cid and c['_sla'] is None and c['_resp'] == 60 and c['_resol'] == 420


def test_estourado_e_aberto_conta_como_fora_do_prazo(hd):
    _chamado(hd, '2026-10-20 12:00:00', prioridade='critica')  # 3 semanas sem resposta
    with hd.conexao() as conn:
        lista = R.anotar_tempos(conn, R.repo.abertos_agora(conn, {}), agora=AGORA)
    assert R.cumprimento(lista, 'resposta') == {'n': 1, 'no_prazo': 0, 'pct': 0}


def test_reabertos_avaliacao_serie_e_comentarios(hd):
    base = {'status': 'Concluído', 'primeira_resposta_em': '2026-11-03 12:00:00', 'data_conclusao': '2026-11-03 15:00:00'}
    _chamado(hd, '2026-11-03 11:00:00', reaberturas=1, avaliacao=5, avaliacao_comentario='Rápido!',
             avaliado_em='2026-11-04 10:00:00', **base)
    _chamado(hd, '2026-11-03 11:00:00', avaliacao=2, avaliacao_comentario='Demorou', avaliado_em='2026-11-04 11:00:00',
             anonimizado_em='2026-11-05 00:00:00', **base)
    _chamado(hd, '2026-11-04 11:00:00', **base)
    _chamado(hd, '2026-11-05 11:00:00')  # aberto
    _chamado(hd, '2026-10-01 11:00:00', **base)  # período anterior
    d = _com(hd, R.desempenho, _f(hd, {'dias': '30'}), ver_tudo=True, agora=AGORA)
    at = d['atual']
    assert at['n'] == 4 and at['reabertos'] == {'n': 1, 'base': 3, 'pct': 33}
    assert at['avaliacao']['media'] == 3.5 and at['avaliacao']['pct_respondidos'] == 67
    assert [r['n'] for r in d['tabelas']['avaliacoes']] == [1, 0, 0, 1, 0]
    assert d['anterior']['n'] == 1 and d['kpis'][0]['var']['texto'] == '▲ 300% (era 1)'
    serie = {r['inicio']: r for r in d['tabelas']['serie']}
    assert not d['semanal'] and len(d['tabelas']['serie']) == 30
    assert serie['2026-11-03']['abertos'] == 2 and serie['2026-11-03']['resolvidos'] == 4  # inclui o aberto antes
    assert [c['comentario'] for c in d['tabelas']['comentarios']] == ['Rápido!']  # anonimizado não aparece
    semanal = _com(hd, R.desempenho, _f(hd, {'dias': '90'}), agora=AGORA)
    assert semanal['semanal'] and all(date.fromisoformat(r['inicio']).weekday() == 0 for r in semanal['tabelas']['serie'])
    assert 'por_tecnico' not in semanal['tabelas'] and 'comentarios' not in semanal['tabelas']


def test_mesclado_e_excluido_nao_contam(hd):
    principal = _chamado(hd, '2026-11-03 11:00:00')
    _chamado(hd, '2026-11-03 11:00:00', mesclado_em=principal)
    _chamado(hd, '2026-11-03 11:00:00', excluido_em='2026-11-04 00:00:00')
    assert _com(hd, R.onde_doi, _f(hd), agora=AGORA)['total'] == 1


# ---------------------------------------------------------------- onde dói

def test_pico_hora_local_recorrentes_e_evitados(hd):
    _equip(hd, 'TI-0001')
    for _ in range(3):
        _chamado(hd, '2026-11-09 11:30:00', equipamento_codigo='TI-0001', problema='Papel atolado',
                 categoria='impressora', status='Concluído', causa='Defeito de hardware',
                 data_conclusao='2026-11-09 13:00:00')
    for _ in range(2):
        _chamado(hd, '2026-11-10 17:10:00', equipamento_codigo='TI-0001', problema='Não imprime', categoria='impressora')
    cid = _chamado(hd, '2026-11-10 17:10:00', categoria='sistemas', email='bia@empresa.exemplo')
    with hd.conexao() as conn:
        conn.execute("INSERT INTO colaboradores (email, nome, setor, criado_em) VALUES ('bia@empresa.exemplo', 'Bia', "
                     "'RH', '2026-01-01')")
        conn.execute("INSERT INTO chamado_mais_um (chamado_id, nome, data_hora) VALUES (?, 'Caio', '2026-11-10 18:00:00')",
                     (cid,))
        conn.execute("INSERT INTO artigo_votos (artigo_id, eleitor, voto, criado_em) VALUES "
                     "(1, 'a', 1, '2026-11-01 12:00:00'), (1, 'b', 1, '2026-11-02 12:00:00'), "
                     "(1, 'c', 0, '2026-11-02 12:00:00'), (2, 'd', 1, '2020-01-01 12:00:00')")
    d = _com(hd, R.onde_doi, _f(hd), agora=AGORA)
    t = d['tabelas']
    horas = {r['hora']: r['n'] for r in t['pico_hora']}
    assert horas['08h'] == 3 and horas['14h'] == 3 and horas['11h'] == 0  # horário local
    assert {r['dia']: r['n'] for r in t['pico_dia']}['Segunda'] == 3
    assert t['pico_matriz'][0]['h08'] == 3 and d['maior_celula'] == 3
    assert t['recorrentes_equipamento'] == [{'codigo': 'TI-0001', 'equipamento': 'Impressora TI-0001',
                                             'problema': 'Papel atolado', 'n': 3}]
    assert t['recorrentes_causa'] == [{'causa': 'Defeito de hardware', 'n': 3}]
    assert t['por_categoria'][0]['categoria'] == 'Impressora' and t['por_categoria'][0]['n'] == 5
    assert {r['setor']: r['n'] for r in t['por_setor']} == {'Faturamento': 5, 'RH': 1}
    assert t['por_equipamento'][0]['n'] == 5 and t['por_causa'][0]['pct'] == 100
    assert d['n_votos'] == 2 and d['mais_um'] == 1 and t['artigos_ajudaram'][0]['n'] == 2
    so_rh = _com(hd, R.onde_doi, _f(hd, {'setor': 'RH'}), agora=AGORA)
    assert so_rh['total'] == 1 and so_rh['mais_um'] == 1
    so_cat = _com(hd, R.onde_doi, _f(hd, {'categoria': 'impressora'}), agora=AGORA)
    assert so_cat['total'] == 5 and so_cat['mais_um'] == 0


# ---------------------------------------------------------------- custo e troca

def _cenario_custo(hd):
    _equip(hd, 'TI-0001', garantia='2025-03-10', custo_centavos=300000, data_compra='2022-01-05', vida_util_meses=48)
    _equip(hd, 'TI-0002', tipo='computador', garantia='2028-01-01')
    for dia in ('03', '04', '05'):  # 3 dias inteiros de expediente: 8 h úteis cada
        _chamado(hd, f'2026-11-{dia} 11:00:00', equipamento_codigo='TI-0001', status='Concluído',
                 data_conclusao=f'2026-11-{dia} 20:00:00')
    _chamado(hd, '2026-11-11 11:00:00', equipamento_codigo='TI-0002')  # aberto desde 08:00 local: 6 h até as 15:00
    with hd.conexao() as conn:
        cfg.salvar_custos(conn, PAINEL, {'custo_impressora': '50,00', 'troca_min_chamados': '3', 'troca_pct_custo': '50'})


def test_custo_parado_garantia_e_regra_de_troca(hd):
    _cenario_custo(hd)
    d = _com(hd, R.custo, _f(hd), agora=AGORA)
    linhas = {r['codigo']: r for r in d['tabelas']['custo_equipamentos']}
    imp, pc = linhas['TI-0001'], linhas['TI-0002']
    assert imp['chamados'] == 3 and imp['minutos_parado'] == 24 * 60 and imp['custo_parado_centavos'] == 120000
    assert imp['pct_compra'] == 40 and imp['garantia_vencida'] and imp['vida_vencida'] and imp['idade_meses'] == 58
    assert imp['sugerir_troca'] and imp['justificativa'] == (
        '3 chamados em 30 dias, fora da garantia desde 03/2025, vida útil de 48 meses vencida (comprado em 01/2022), '
        '24 h úteis parado (R$ 1.200), o que dá 40% do valor de compra')
    assert pc['minutos_parado'] == 360 and pc['custo_parado_centavos'] is None and not pc['sugerir_troca']
    assert d['sem_custo'] == ['Computador'] and d['total_centavos'] == 120000
    assert [r['codigo'] for r in d['sugestoes']] == ['TI-0001']
    # só pela regra do custo: garantia em dia, mas o parado já passa de 30% da compra
    with hd.conexao() as conn:
        conn.execute("UPDATE equipamentos SET garantia = '2030-01-01', vida_util_meses = NULL WHERE codigo = 'TI-0001'")
        cfg.salvar_custos(conn, PAINEL, {'custo_impressora': '50', 'troca_min_chamados': '3', 'troca_pct_custo': '30'})
    imp = _com(hd, R.custo, _f(hd), agora=AGORA)['tabelas']['custo_equipamentos'][0]
    assert imp['sugerir_troca'] and 'garantia' not in imp['justificativa']
    with hd.conexao() as conn:
        cfg.salvar_custos(conn, PAINEL, {'custo_impressora': '50', 'troca_min_chamados': '3', 'troca_pct_custo': '90'})
    assert not _com(hd, R.custo, _f(hd), agora=AGORA)['tabelas']['custo_equipamentos'][0]['sugerir_troca']


def test_tempo_parado_recortado_ao_periodo(hd):
    _equip(hd, 'TI-0003')
    _chamado(hd, '2026-11-01 11:00:00', equipamento_codigo='TI-0003')  # aberto antes do período de 7 dias
    d = _com(hd, R.custo, _f(hd, {'dias': '7'}), agora=AGORA)
    r = d['tabelas']['custo_equipamentos'][0]
    # período 05/11 a 11/11: qui, sex, seg, ter (9 h úteis: 8-18 menos almoço) + qua até 15:00 (6 h) = 42 h;
    # nenhum chamado ABERTO nele
    assert r['chamados'] == 0 and r['minutos_parado'] == 42 * 60


def test_consumo_de_suprimentos(hd):
    _equip(hd, 'TI-0001')
    _equip(hd, 'TI-0009', setor='RH')
    with hd.conexao() as conn:
        sid = conn.execute("INSERT INTO suprimentos (nome, unidade, estoque, criado_em) VALUES ('Toner', 'un', 10, "
                           "'2026-01-01')").lastrowid
        for qtd, eq, quando in ((-2, 'TI-0001', '2026-11-01 12:00:00'), (-1, None, '2026-11-02 12:00:00'),
                                (5, None, '2026-11-02 12:00:00'), (-4, 'TI-0001', '2026-01-01 12:00:00')):
            conn.execute('INSERT INTO suprimento_movimentos (suprimento_id, quantidade, equipamento_codigo, quando) '
                         'VALUES (?, ?, ?, ?)', (sid, qtd, eq, quando))
    t = _com(hd, R.custo, _f(hd), agora=AGORA)['tabelas']
    assert t['consumo_suprimento'] == [{'suprimento': 'Toner', 'unidade': 'un', 'total': 3, 'saidas': 2,
                                        'equipamentos': 1, 'media_mensal': 3.0}]
    assert t['consumo_equipamento'][0]['codigo'] == 'TI-0001' and t['consumo_equipamento'][0]['total'] == 2
    assert _com(hd, R.custo, _f(hd, {'setor': 'RH'}), agora=AGORA)['tabelas']['consumo_suprimento'] == []


# ---------------------------------------------------------------- hoje

def test_hoje_atrasados_atencao_incidentes(hd):
    velho = _chamado(hd, '2026-10-20 12:00:00', prioridade='critica')
    _chamado(hd, '2026-11-11 17:50:00', status='Aguardando Colaborador', responsavel='x')
    _chamado(hd, '2026-11-10 12:00:00', status='Concluído', data_conclusao='2026-11-11 16:00:00')
    with hd.conexao() as conn:
        aid = conn.execute("INSERT INTO avisos (titulo, nivel, criado_em) VALUES ('Internet fora', 'critico', "
                           "'2026-11-11 12:00:00')").lastrowid
        conn.execute('UPDATE chamados SET aviso_id = ? WHERE id = ?', (aid, velho))
    d = _com(hd, R.hoje, {'setor': '', 'categoria': ''}, agora=AGORA)
    k = {x['rotulo']: x for x in d['kpis']}
    assert k['Abertos']['valor'] == '2' and k['Atrasados (SLA)']['valor'] == '1'
    assert k['Atrasados (SLA)']['fila'] == {'visao': 'atrasados'} and k['Sem responsável']['valor'] == '1'
    assert k['Aguardando colaborador']['valor'] == '1' and k['Resolvidos hoje']['valor'] == '1'
    assert k['Incidentes ativos']['valor'] == '1'
    assert [c['id'] for c in d['tabelas']['atencao']] == [velho]
    assert d['tabelas']['incidentes'][0]['chamados'] == 1
    assert {r['chave']: r['n'] for r in d['tabelas']['hoje_prioridade']}['critica'] == 1


# ---------------------------------------------------------------- telas, permissões e exportação

ABAS = ('/admin/relatorios', '/admin/relatorios/onde-doi', '/admin/relatorios/desempenho', '/admin/relatorios/custo')


def _graficos_tem_tabela(html):
    """Cada desenho (role="img") tem a tabela equivalente ("Ver como tabela") logo depois, na mesma figura."""
    for fig in re.findall(r'<figure class="rel-graf">.*?</figure>', html, flags=re.S):
        if 'role="img"' in fig:
            assert 'Ver como tabela' in fig and '<table' in fig and '<caption>' in fig and 'aria-label=' in fig


def test_abas_renderizam_vazias_e_com_dados(hd, adm):
    for url in ABAS:
        r = adm.cliente.get(url)
        assert r.status_code == 200, url
        html = r.get_data(as_text=True)
        assert 'relatorios.css' in html and 'aria-current="page"' in html
        _graficos_tem_tabela(html)
    assert 'Nada atrasado' in adm.cliente.get('/admin/relatorios').get_data(as_text=True)
    _cenario_custo(hd)
    _par_com_pausa(hd, 'normal')
    for url in ABAS:
        for args in ('', '?dias=365', '?de=2026-11-01&ate=2026-11-11&setor=Faturamento', '?categoria=impressora',
                     '?dias=abc&de=x'):
            r = adm.cliente.get(url + args)
            assert r.status_code == 200, url + args
            _graficos_tem_tabela(r.get_data(as_text=True))
    # Período fixo: o padrão (últimos 30 dias) depende do relógio e deixaria os chamados do cenário de fora.
    html = adm.cliente.get('/admin/relatorios/custo?de=2026-11-01&ate=2026-11-11').get_data(as_text=True)
    assert 'fora da garantia desde 03/2025' in html and '/admin/configuracoes#custos' in html
    html = adm.cliente.get('/admin/relatorios/onde-doi').get_data(as_text=True)
    assert 'role="img"' in html and 'estimativa' in html


def test_permissoes_tecnico_e_admin(hd, adm, tec):
    _par_com_pausa(hd, 'normal')
    assert tec.cliente.get('/admin/relatorios/custo').status_code == 403
    html = tec.cliente.get('/admin/relatorios/desempenho').get_data(as_text=True)
    assert 'Carga por técnico' not in html and 'Inventário e custo' not in html and 'Ranking de equipamentos' in html
    assert tec.cliente.get('/admin/relatorios/por_tecnico.csv').status_code == 403
    assert tec.cliente.get('/admin/relatorios/custo_equipamentos.xlsx').status_code == 403
    assert tec.cliente.get('/admin/relatorios/serie.csv').status_code == 200
    html = adm.cliente.get('/admin/relatorios/desempenho').get_data(as_text=True)
    assert 'Carga por técnico' in html and 'Inventário e custo' in html
    assert adm.cliente.get('/admin/relatorios/por_tecnico.csv').status_code == 200
    gestor = hd.entrar_como('ge', 'gestor')
    for url in ABAS + ('/admin/relatorios/serie.csv',):
        assert gestor.cliente.get(url).status_code == 403
        assert hd.cliente().get(url).status_code == 302  # sem login: vai para o login
        assert hd.colaborador('ze@empresa.exemplo').cliente.get(url).status_code == 302


def test_menu_e_ranking_na_navegacao(tec):
    html = tec.cliente.get('/admin').get_data(as_text=True)
    assert 'href="/admin/relatorios"' in html and '>Ranking<' not in html
    html = tec.cliente.get('/admin/ranking').get_data(as_text=True)
    assert 'Ranking de equipamentos' in html and 'href="/admin/relatorios/onde-doi"' in html


@pytest.mark.parametrize('tabela', ['atencao', 'serie', 'por_categoria', 'custo_equipamentos', 'pico_matriz'])
def test_exportar_csv_e_xlsx_com_auditoria(hd, adm, tabela):
    _cenario_custo(hd)
    _chamado(hd, '2026-11-09 11:00:00', descricao='=HYPERLINK("http://mal")', categoria='impressora')
    r = adm.cliente.get(f'/admin/relatorios/{tabela}.csv?dias=90&categoria=impressora')
    assert r.status_code == 200 and 'attachment' in r.headers['Content-Disposition']
    cab = r.data.decode('utf-8-sig').splitlines()[0]
    assert cab.split(';')[0] == R.TABELAS[tabela].colunas[0][1]
    r = adm.cliente.get(f'/admin/relatorios/{tabela}.xlsx')
    assert r.status_code == 200 and r.mimetype.endswith('spreadsheetml.sheet')
    with zipfile.ZipFile(io.BytesIO(r.data)) as z:
        assert R.TABELAS[tabela].colunas[-1][1].replace('“', '') in z.read('xl/worksheets/sheet1.xml').decode().replace('“', '')
    aud = [a for a in hd.auditoria('relatorio.exportar') if a['alvo_id'] == tabela]
    depois = json.loads(aud[0]['depois'])
    assert len(aud) == 2 and depois['formato'] == 'csv' and depois['filtros']['categoria'] == 'impressora'
    assert isinstance(depois['linhas'], int)


def test_exportar_protege_formula_e_datas_locais(hd, adm):
    cid = _chamado(hd, '2026-10-20 12:00:00', prioridade='critica', descricao='=HYPERLINK("http://mal")')
    texto = adm.cliente.get('/admin/relatorios/atencao.csv').data.decode('utf-8-sig')
    assert "'=HYPERLINK" in texto and f'{cid};' in texto and '20/10/2026 09:00' in texto  # 12:00 UTC = 09:00 local
    assert '(horário local)' in texto.splitlines()[0]


def test_exportar_tabela_ou_formato_desconhecido(adm):
    assert adm.cliente.get('/admin/relatorios/nao_existe.csv').status_code == 404
    assert adm.cliente.get('/admin/relatorios/serie.pdf').status_code == 404


def test_toda_tabela_registrada_exporta(hd, adm):
    """Cada tabela do registro sai pelas mesmas linhas da tela (banco vazio: só o cabeçalho, sem erro)."""
    for chave in R.TABELAS:
        assert adm.cliente.get(f'/admin/relatorios/{chave}.csv').status_code == 200, chave


# ---------------------------------------------------------------- configuração "custos"

def test_config_custos_salvar_validar_historico_restaurar(hd, adm):
    html = adm.cliente.get('/admin/configuracoes').get_data(as_text=True)
    assert 'id="custos"' in html and 'name="custo_impressora"' in html
    r = adm.cliente.post('/admin/configuracoes', data={'_csrf': adm.token, 'secao': 'custos', 'custo_impressora': '1.234,50',
                                                       'custo_rede': '90', 'troca_min_chamados': '4',
                                                       'troca_pct_custo': '60'})
    assert r.status_code == 302
    with hd.conexao() as conn:
        c = cfg.obter(conn, 'custos')
    assert c['hora_parado_centavos']['impressora'] == 123450 and c['hora_parado_centavos']['rede'] == 9000
    assert c['troca_min_chamados'] == 4 and hd.auditoria('config.custos')
    for ruim in ({'custo_impressora': '-5'}, {'custo_impressora': '100001'}, {'custo_impressora': 'abc'},
                 {'troca_min_chamados': '0'}, {'troca_pct_custo': 'x'}):
        dados = {'custo_impressora': '1', 'troca_min_chamados': '3', 'troca_pct_custo': '50', **ruim}
        with hd.conexao() as conn, pytest.raises(cfg.Erro):
            cfg.salvar_custos(conn, PAINEL, dados)
    with hd.conexao() as conn:
        versoes = cfg.historico(conn, 'custos')
        assert [v['acao'] for v in versoes] == ['config.custos', 'config.original']
        cfg.restaurar(conn, PAINEL, versoes[1]['id'])
        assert cfg.obter(conn, 'custos')['hora_parado_centavos']['impressora'] == 0
        with pytest.raises(cfg.Erro):
            cfg._validar_restauracao('custos', {'hora_parado_centavos': {'impressora': -1}, 'troca_min_chamados': 3,
                                                'troca_pct_custo': 50})
    assert cfg.reais_para_centavos('R$ 30') == 3000 and cfg.reais_para_centavos('') == 0
    assert cfg.reais_para_centavos('12.5') == 1250 and cfg.centavos_para_reais(3050) == '30,50'
    # revisão: "1.500" (milhar sem vírgula) é R$ 1.500, não R$ 1,50; expoente enorme é Erro, não 500
    assert cfg.reais_para_centavos('1.500') == 150000 and cfg.reais_para_centavos('12.50') == 1250
    for ruim in ('1e999999', '100001'):
        with pytest.raises(cfg.Erro):
            cfg.reais_para_centavos(ruim)
    assert adm.cliente.get('/admin/configuracoes/historico?secao=custos').status_code == 200
