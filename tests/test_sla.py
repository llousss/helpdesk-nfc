"""SLA em horário comercial: dias úteis, almoço, feriado, pausa em "Aguardando colaborador", risco/estouro."""
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from helpdesk.servicos import sla
from helpdesk.servicos.sla import Expediente

BRT = timezone(timedelta(hours=-3))
EXP = Expediente.de_config({'dias': [0, 1, 2, 3, 4], 'inicio': '08:00', 'fim': '18:00', 'almoco_inicio': '12:00',
                            'almoco_fim': '13:00'})  # 9 h úteis por dia


def t(dia, hora, minuto=0):
    """Horário de Brasília -> datetime UTC. dia: 9 = segunda 09/11/2026."""
    return datetime(2026, 11, dia, hora, minuto, tzinfo=BRT).astimezone(UTC)


def test_minutos_uteis_dentro_do_expediente_e_almoco():
    assert EXP.minutos_uteis(t(9, 9), t(9, 11)) == 120
    assert EXP.minutos_uteis(t(9, 11), t(9, 14)) == 120  # almoço não conta
    assert EXP.minutos_uteis(t(9, 7), t(9, 8, 30)) == 30  # antes do expediente não conta
    assert EXP.minutos_uteis(t(9, 17), t(10, 9)) == 120  # a noite não conta


def test_fim_de_semana_nao_conta():
    # sexta 13/11 17h -> segunda 16/11 9h: 1 h na sexta + 1 h na segunda
    assert EXP.minutos_uteis(t(13, 17), t(16, 9)) == 120


def test_feriado_nao_conta():
    com_feriado = Expediente.de_config({'inicio': '08:00', 'fim': '18:00', 'almoco_inicio': '12:00',
                                        'almoco_fim': '13:00'}, feriados=['2026-11-20'])
    assert EXP.minutos_uteis(t(19, 17), t(23, 9)) == 120 + 9 * 60  # quinta 17h -> segunda 9h (sexta útil)
    assert com_feriado.minutos_uteis(t(19, 17), t(23, 9)) == 120  # sexta 20/11 feriado


def test_somar_uteis_pula_noite_almoco_e_fim_de_semana():
    assert EXP.somar_uteis(t(9, 11), 120) == t(9, 14)  # passa pelo almoço
    assert EXP.somar_uteis(t(13, 17), 120) == t(16, 9)  # sexta 17h + 2 h úteis = segunda 9h
    assert EXP.somar_uteis(t(14, 10), 30) == t(16, 8, 30)  # sábado: começa na segunda
    assert EXP.somar_uteis(t(9, 19), 0) == t(10, 8)  # fora do expediente: próximo instante útil


def _c(**kw):
    base = {'id': 1, 'status': 'Pendente', 'data_hora': t(9, 9), 'primeira_resposta_em': None, 'data_conclusao': None}
    base.update(kw)
    return base


POL = {'prioridade': 'normal', 'categoria': '', 'resposta_min': 240, 'resolucao_min': 1440}


def test_estados_ok_risco_estourado():
    s = sla.calcular(_c(), POL, [], EXP, agora=t(9, 10))
    assert s['tipo'] == 'resposta' and s['principal']['estado'] == sla.OK and s['principal']['restante'] == 180
    assert s['principal']['prazo'] == t(9, 14)  # 9h + 4 h úteis com almoço = 14h
    s = sla.calcular(_c(), POL, [], EXP, agora=t(9, 13, 30))
    assert s['principal']['estado'] == sla.RISCO  # faltam 30 min de 240 (<= 25%)
    s = sla.calcular(_c(), POL, [], EXP, agora=t(9, 15))
    assert s['principal']['estado'] == sla.ESTOURADO and s['principal']['restante'] == -60
    assert 'atrasada 1 h' in sla.resumo(s)


def test_primeira_resposta_cumprida_passa_para_resolucao():
    s = sla.calcular(_c(status='Em Andamento', primeira_resposta_em=t(9, 10)), POL, [], EXP, agora=t(9, 16))
    assert s['resposta']['estado'] == sla.CUMPRIDO
    assert s['tipo'] == 'resolucao' and s['resolucao']['estado'] == sla.OK


def test_pausa_aguardando_colaborador_para_o_relogio():
    # aguardando das 10h às 15h: o relógio da resolução não anda nesse intervalo
    pausas = [{'inicio': t(9, 10), 'fim': t(9, 15)}]
    c = _c(status='Em Andamento', primeira_resposta_em=t(9, 9, 30))
    sem = sla.calcular(c, POL, [], EXP, agora=t(9, 16))
    com = sla.calcular(c, POL, pausas, EXP, agora=t(9, 16))
    assert sem['resolucao']['usado'] == 6 * 60
    assert com['resolucao']['usado'] == 2 * 60  # 9-10h e 15-16h
    assert com['resolucao']['prazo'] > sem['resolucao']['prazo']


def test_pausa_aberta_mostra_pausado_sem_prazo():
    c = _c(status='Aguardando Colaborador', primeira_resposta_em=t(9, 9, 30))
    s = sla.calcular(c, POL, [{'inicio': t(9, 10), 'fim': None}], EXP, agora=t(10, 17))
    assert s['resolucao']['estado'] == sla.PAUSADO and s['resolucao']['prazo'] is None
    assert s['resolucao']['usado'] == 60
    assert sla.resumo(s) == 'pausado (aguardando colaborador)'


def test_concluido_no_prazo_e_fora_do_prazo():
    ok = sla.calcular(_c(status='Concluído', primeira_resposta_em=t(9, 10), data_conclusao=t(9, 16)), POL, [], EXP)
    assert ok['resolucao']['estado'] == sla.CUMPRIDO
    tarde = sla.calcular(_c(status='Concluído', primeira_resposta_em=t(9, 10), data_conclusao=t(13, 16)), POL, [],
                         EXP)
    assert tarde['resolucao']['estado'] == sla.VIOLADO


def test_politica_por_categoria_vence_a_geral():
    pols = [{'prioridade': 'alta', 'categoria': '', 'resposta_min': 60, 'resolucao_min': 480},
            {'prioridade': 'alta', 'categoria': 'impressora', 'resposta_min': 30, 'resolucao_min': 120}]
    assert sla.politica(pols, 'alta', 'impressora')['resposta_min'] == 30
    assert sla.politica(pols, 'alta', 'email')['resposta_min'] == 60
    assert sla.politica(pols, 'baixa', 'email') is None


def test_expediente_invalido_e_textos():
    with pytest.raises(ValueError):
        Expediente.de_config({'inicio': '18:00', 'fim': '08:00'})
    assert sla.texto_minutos(45) == '45 min' and sla.texto_minutos(150) == '2 h 30'
    assert sla.texto_minutos(26 * 60) == '1 d 2 h'
    assert Expediente.de_config({}, feriados=[date(2026, 12, 25)]).util(date(2026, 12, 25)) is False


# ---------------------------------------------------------------- integrado ao app (pausa gravada no banco)

def test_pausa_gravada_ao_pedir_resposta_e_retomada_quando_o_colaborador_responde(hd):
    from helpdesk.db.repositorios import console as repo_console
    a = hd.colaborador('ana@empresa.exemplo')
    r = a.cliente.post('/abrir-chamado', data={'_csrf': a.token, 'categoria': 'computador',
                                               'descricao': 'PC lento demais'}, content_type='multipart/form-data')
    assert r.status_code == 302
    cid = hd.ultimo_id()
    tok = hd.entrar()
    hd.c.post(f'/admin/chamado/{cid}/responder', data={'_csrf': tok, 'texto': 'Qual programa?',
                                                         'status_depois': 'Aguardando Colaborador'})
    with hd.conexao() as conn:
        pausas = repo_console.pausas(conn, [cid])[cid]
    assert len(pausas) == 1 and pausas[0]['fim'] is None
    assert hd.chamado(cid)['primeira_resposta_em']
    a.cliente.post(f'/chamado/{cid}/mensagem', data={'_csrf': a.token, 'texto': 'O ERP'})
    with hd.conexao() as conn:
        pausas = repo_console.pausas(conn, [cid])[cid]
    assert hd.chamado(cid)['status'] == 'Em Andamento'
    assert pausas[0]['fim'] is not None  # o relógio voltou a correr
