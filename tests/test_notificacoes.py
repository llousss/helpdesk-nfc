"""Central de notificações (fase 07): canais por preferência, deduplicação, agrupamento, retentativa, sino, WhatsApp
(só em modo log), e-mail de entrada, resumo diário, exportação e /saude. Nenhum teste fala com SMTP, IMAP ou gateway."""
import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

import pytest

from helpdesk.seguranca import permissoes as P
from helpdesk.servicos import canais, central, entrada_email
from helpdesk.servicos import preferencias as prefs
from helpdesk.servicos.notificacoes import Mensagem

COLAB = 'ana@empresa.exemplo'


@pytest.fixture
def hdw(pasta, monkeypatch):
    """App com WhatsApp em modo log (o colaborador pode optar)."""
    import apoio
    monkeypatch.setenv('WPP_MODO', 'log')
    return apoio.Contexto(pasta)


@pytest.fixture
def tec(hdw):
    hdw.entrar()
    return hdw.entrar_como('carlos', P.TECNICO, 'Carlos Lima')


def _abrir(hd, email=COLAB, nome='Ana', descricao='Impressora não imprime'):
    r = hd.cliente().post('/abrir-chamado', data={'nome': nome, 'email': email, 'descricao': descricao},
                          content_type='multipart/form-data')
    assert r.status_code in (200, 302), r.data[:300]
    hd.resetar_limitador()
    return hd.ultimo_id()


def _post(cli, url, tok, **dados):
    return cli.post(url, data={'_csrf': tok, **dados}, headers={'X-HD-Fetch': '1'})


def _fila(hd):
    with hd.conexao() as conn:
        return [dict(r) for r in conn.execute('SELECT * FROM notificacoes ORDER BY id')]


def _sino(hd, para):
    with hd.conexao() as conn:
        return [dict(r) for r in conn.execute('SELECT * FROM notificacoes_internas WHERE para = ? ORDER BY id',
                                              (para,))]


def _wpp(hd, ana):
    with hd.conexao() as conn:
        conn.execute("UPDATE colaboradores SET notif_wpp = 1, telefone = '11 91234-5678' WHERE email = ?", (ana,))


def _enfileirar(hd, msgs, quando=None):
    with hd.conexao() as conn:
        return central.enfileirar(conn, hd.correio, msgs, quando)


def _msg(dest=COLAB, evento='resposta', chamado=7, assunto='Chamado #7: nova resposta do TI', corpo='Olá, Ana!\n\nOi\n',
         **kw):
    return Mensagem(dest, assunto, corpo, evento=evento, chamado=chamado, resumo='Nova resposta do TI.', nome='Ana',
                    **kw)


# ---------------------------------------------------------------- ponta a ponta: uma notificação por canal, agrupada

def test_mudancas_seguidas_viram_uma_mensagem_por_canal(hdw, tec):
    hdw.colaborador(COLAB, 'Ana Souza')
    _wpp(hdw, COLAB)
    cid = _abrir(hdw)
    hdw.processar_notificacoes()  # a confirmação sai na hora (SEM_ESPERA)
    hdw.correio._enviados.clear()
    wpp = central.adaptadores(hdw.ext)['wpp']

    # três mudanças em sequência: assumir (Em atendimento), responder e concluir
    assert _post(tec.cliente, f'/admin/chamado/{cid}/assumir', tec.token).status_code == 200
    _post(tec.cliente, f'/admin/chamado/{cid}/responder', tec.token, texto='Já estou indo', interna='0')
    _post(tec.cliente, f'/status/{cid}', tec.token, status='Concluído', solucao='Toner trocado',
          causa='Defeito de hardware')

    pendentes = [n for n in _fila(hdw) if n['estado'] == 'pendente']
    por_canal = {(n['canal'], n['destino']): n for n in pendentes}
    assert set(por_canal) == {('email', COLAB), ('wpp', '5511912345678')}
    assert [p['evento'] for p in json.loads(por_canal[('email', COLAB)]['partes'])] == [
        'andamento', 'resposta', 'concluido']
    # WhatsApp: só os eventos que a pessoa quer por WhatsApp (padrão: resposta e resolvido)
    assert [p['evento'] for p in json.loads(por_canal[('wpp', '5511912345678')]['partes'])] == ['resposta', 'concluido']
    # o agrupamento segura a saída: nada sai antes da hora
    assert central.processar(hdw.ext) == 0

    assert hdw.processar_notificacoes() == 2
    para_ana = [a for d, a in hdw.correio._enviados if d == COLAB]
    assert len(para_ana) == 1 and f'#{cid}' in para_ana[0] and '+2 novidades' in para_ana[0]
    assert len(wpp.registrados) == 1 and '+1 novidade' in wpp.registrados[0][1]
    assert f'/chamado/{cid}' in wpp.registrados[0][1]
    assert {n['estado'] for n in _fila(hdw)} == {'registrado'}  # modo log: nada foi enviado de verdade

    sino = _sino(hdw, f'colab:{COLAB}')
    assert len(sino) == 1 and sino[0]['vezes'] == 4  # recebido + 3 mudanças, um item só
    html = hdw.correio.html[-1][1]
    assert 'lang="pt-BR"' in html and 'Abrir o chamado' in html and f'/chamado/{cid}' in html


def test_sem_conta_no_portal_so_email_como_antes(hdw, tec):
    cid = _abrir(hdw, email='bruno@empresa.exemplo', nome='Bruno')
    hdw.processar_notificacoes()  # a confirmação sai na hora, antes da próxima mudança
    assert _post(tec.cliente, f'/admin/chamado/{cid}/assumir', tec.token).status_code == 200
    hdw.processar_notificacoes()
    canais_usados = {(n['canal'], n['destino']) for n in _fila(hdw)}
    assert ('wpp', '5511912345678') not in canais_usados
    assert _sino(hdw, 'colab:bruno@empresa.exemplo') == []
    assert sum(1 for d, _ in hdw.correio.enviados if d == 'bruno@empresa.exemplo') == 2  # confirmação + andamento


# ---------------------------------------------------------------- deduplicação e agrupamento

def test_deduplicacao_ignora_a_mesma_mensagem_em_poucos_minutos(hdw):
    t0 = datetime(2026, 11, 12, 13, 0, tzinfo=UTC)
    assert _enfileirar(hdw, [_msg(), _msg()], t0) == 1
    assert _enfileirar(hdw, [_msg()], t0 + timedelta(minutes=5)) == 0
    assert len(json.loads(_fila(hdw)[0]['partes'])) == 1
    # outra mensagem (texto diferente) no mesmo chamado: não é repetida, entra no grupo
    assert _enfileirar(hdw, [_msg(corpo='Olá, Ana!\n\nOutra coisa\n')], t0 + timedelta(minutes=5)) == 1
    assert len(_fila(hdw)) == 1 and len(json.loads(_fila(hdw)[0]['partes'])) == 2
    # passou a janela de deduplicação: a mesma mensagem vale de novo
    assert _enfileirar(hdw, [_msg()], t0 + timedelta(minutes=central.DEDUP_MIN + 1)) == 1


def test_agrupamento_adia_ate_a_ultima_novidade_sem_passar_do_limite(hdw):
    t0 = datetime(2026, 11, 12, 13, 0, tzinfo=UTC)
    _enfileirar(hdw, [_msg(corpo='a')], t0)
    n = _fila(hdw)[0]
    assert n['liberar_em'] == '2026-11-12 13:03:00' and n['limite_grupo'] == '2026-11-12 13:10:00'
    _enfileirar(hdw, [_msg(corpo='b')], t0 + timedelta(minutes=2))
    assert _fila(hdw)[0]['liberar_em'] == '2026-11-12 13:05:00'
    _enfileirar(hdw, [_msg(corpo='c')], t0 + timedelta(minutes=9))
    assert _fila(hdw)[0]['liberar_em'] == '2026-11-12 13:10:00'  # limite do grupo
    # outro chamado, outro destinatário: mensagens separadas
    _enfileirar(hdw, [_msg(corpo='d', chamado=8), _msg(dest='bia@empresa.exemplo', corpo='e')], t0)
    assert len(_fila(hdw)) == 3
    # depois que o grupo saiu, a próxima novidade abre outra mensagem
    hdw.processar_notificacoes()
    _enfileirar(hdw, [_msg(corpo='f')], t0 + timedelta(minutes=11))
    assert len(_fila(hdw)) == 4


def test_urgente_nao_agrupa_nem_espera_e_o_codigo_nao_fica_guardado(hdw):
    t0 = datetime.now(UTC)
    _enfileirar(hdw, [Mensagem(COLAB, 'Seu código de acesso ao Suporte TI: 123456', 'Código: 123456', 'codigo',
                               evento='codigo', urgente=True)], t0)
    n = _fila(hdw)[0]
    assert n['urgente'] == 1 and n['chave_grupo'] is None and n['liberar_em'] <= central._utc(t0)
    assert '123456' in hdw.correio.corpos[-1][2]  # saiu (modo log)...
    assert '123456' not in _fila(hdw)[0]['partes']  # ...e a fila não guarda o código


# ---------------------------------------------------------------- retentativa

def test_retentativa_com_espera_crescente_e_desistencia(hdw, monkeypatch):
    chamadas = []

    def falha(self, n, partes):
        chamadas.append(n['id'])
        raise canais.ErroCanal('SMTP fora do ar')
    monkeypatch.setattr(canais.Email, 'enviar', falha)
    _enfileirar(hdw, [_msg()])
    esperas = []
    for _ in range(len(central.ESPERAS_MIN)):
        antes = datetime.now(UTC)
        assert hdw.processar_notificacoes() == 0
        n = _fila(hdw)[0]
        assert n['estado'] == 'pendente' and n['ultimo_erro'] == 'SMTP fora do ar'
        liberar = datetime.strptime(n['liberar_em'], '%Y-%m-%d %H:%M:%S').replace(tzinfo=UTC)
        esperas.append(round((liberar - antes).total_seconds() / 60))
        assert central.processar(hdw.ext) == 0  # sem forçar: ainda não é hora
    assert esperas == list(central.ESPERAS_MIN)
    hdw.processar_notificacoes()
    n = _fila(hdw)[0]
    assert n['estado'] == 'falhou' and n['tentativas'] == len(central.ESPERAS_MIN) + 1
    assert len(chamadas) == len(central.ESPERAS_MIN) + 1


def test_erro_permanente_desiste_na_hora_e_reenviar_pela_tela(hdw, monkeypatch):
    def recusa(self, n, partes):
        raise canais.ErroCanal('telefone inválido', temporario=False)
    monkeypatch.setattr(canais.Email, 'enviar', recusa)
    _enfileirar(hdw, [_msg()])
    hdw.processar_notificacoes()
    n = _fila(hdw)[0]
    assert n['estado'] == 'falhou' and n['tentativas'] == 1
    monkeypatch.undo()
    tok = hdw.entrar()
    r = hdw.c.post('/admin/saude/notificacoes', data={'_csrf': tok, 'acao': 'reenviar', 'id': n['id']})
    assert r.status_code == 302
    hdw.processar_notificacoes()
    assert _fila(hdw)[0]['estado'] == 'registrado'
    assert hdw.auditoria('notificacao.reenviar')


def test_duas_instancias_nao_enviam_a_mesma_mensagem(hdw):
    _enfileirar(hdw, [_msg()])
    nid = _fila(hdw)[0]['id']
    with hdw.conexao() as conn:
        from helpdesk.db.repositorios import notificacoes as repo
        assert repo.reservar(conn, nid) is True
        assert repo.reservar(conn, nid) is False


# ---------------------------------------------------------------- preferências e silêncio

def test_preferencias_do_colaborador_respeitadas(hdw):
    hdw.colaborador(COLAB, 'Ana')
    _wpp(hdw, COLAB)
    with hdw.conexao() as conn:  # e-mail desligado no geral; "Em atendimento" só no sino
        conn.execute('UPDATE colaboradores SET notif_email = 0, notif_prefs = ? WHERE email = ?',
                     (json.dumps({'eventos': {'andamento': ['interno'], 'resposta': ['email', 'wpp']}}), COLAB))
    _enfileirar(hdw, [_msg(evento='andamento', corpo='a'), _msg(evento='resposta', corpo='b', chamado=9)])
    canais_usados = sorted((n['canal'], n['chamado_id']) for n in _fila(hdw))
    assert canais_usados == [('wpp', 9)]  # sem e-mail (desligado), resposta sem sino (desmarcado)
    assert [s['chamado_id'] for s in _sino(hdw, f'colab:{COLAB}')] == [7]


def test_codigo_de_acesso_sempre_sai_mesmo_com_tudo_desligado(hdw):
    hdw.colaborador(COLAB)
    with hdw.conexao() as conn:
        conn.execute('UPDATE colaboradores SET notif_email = 0 WHERE email = ?', (COLAB,))
    _enfileirar(hdw, [Mensagem(COLAB, 'Seu código de acesso ao Suporte TI: 1', 'x', 'codigo', evento='codigo',
                               urgente=True)])
    assert [n['canal'] for n in _fila(hdw)] == ['email']


def test_horario_de_silencio_adia_o_nao_urgente(hdw):
    hdw.colaborador(COLAB)
    with hdw.conexao() as conn:
        conn.execute('UPDATE colaboradores SET notif_prefs = ? WHERE email = ?',
                     (json.dumps({'silencio': ['22:00', '07:00']}), COLAB))
    noite = datetime.now().astimezone().replace(hour=23, minute=30, second=0, microsecond=0)
    _enfileirar(hdw, [_msg()], noite.astimezone(UTC))
    n = _fila(hdw)[0]
    fim = (noite + timedelta(days=1)).replace(hour=7, minute=0).astimezone(UTC).strftime('%Y-%m-%d %H:%M:%S')
    assert n['liberar_em'] == fim and n['limite_grupo'] >= fim
    _enfileirar(hdw, [_msg(urgente=True, corpo='urgente')], noite.astimezone(UTC))  # urgente: na hora
    assert _fila(hdw)[1]['liberar_em'] == central._utc(noite.astimezone(UTC))


def test_silencio_que_vira_a_noite():
    def h(hh, mm):
        return datetime(2026, 11, 12, hh, mm).astimezone()
    s = ['22:00', '07:00']
    assert prefs.em_silencio(s, h(23, 0)) and prefs.em_silencio(s, h(6, 59)) and not prefs.em_silencio(s, h(7, 0))
    assert not prefs.em_silencio(['12:00', '13:00'], h(13, 0)) and prefs.em_silencio(['12:00', '13:00'], h(12, 30))
    assert prefs.colab('{lixo')['eventos']['resposta'] == ['email', 'wpp', 'interno']  # JSON ruim = padrão


def test_tela_de_preferencias_do_colaborador(hdw):
    a = hdw.colaborador(COLAB, 'Ana')
    html = a.cliente.get('/preferencias').get_data(as_text=True)
    assert 'O que avisar' in html and 'Horário de silêncio' in html and 'WhatsApp' in html
    r = a.cliente.post('/preferencias', data={'_csrf': a.token, 'nome': 'Ana', 'setor': 'Faturamento',
                                              'notif_email': '1', 'tem_eventos': '1', 'ev_resposta_email': '1',
                                              'ev_concluido_interno': '1', 'silencio_ligado': '1',
                                              'silencio_de': '21:00', 'silencio_ate': '06:30'})
    assert r.status_code == 302
    with hdw.conexao() as conn:
        p = prefs.colab(conn.execute('SELECT notif_prefs FROM colaboradores WHERE email = ?', (COLAB,)).fetchone()[0])
    assert p['eventos']['resposta'] == ['email'] and p['eventos']['concluido'] == ['interno']
    assert p['eventos']['andamento'] == [] and p['silencio'] == ['21:00', '06:30']
    r = a.cliente.post('/preferencias', data={'_csrf': a.token, 'nome': 'Ana', 'tem_eventos': '1',
                                              'silencio_ligado': '1', 'silencio_de': '25:00', 'silencio_ate': '1'})
    assert r.status_code == 400 and 'Horário de silêncio inválido' in r.get_data(as_text=True)


# ---------------------------------------------------------------- TI: sino, preferências, resumo

def test_sino_da_ti_novo_para_todos_resposta_so_para_quem_atende(hdw, tec):
    hdw.entrar_como('duda', P.TECNICO, 'Duda')
    cid = _abrir(hdw)
    assert len(_sino(hdw, 'ti:carlos')) == 1 and len(_sino(hdw, 'ti:duda')) == 1
    _post(tec.cliente, f'/admin/chamado/{cid}/assumir', tec.token)
    a = hdw.colaborador(COLAB, 'Ana')
    r = a.cliente.post(f'/chamado/{cid}/mensagem', data={'_csrf': a.token, 'texto': 'Ainda não voltou'})
    assert r.status_code in (200, 302)
    carlos = _sino(hdw, 'ti:carlos')
    assert len(carlos) == 1 and carlos[0]['vezes'] == 2 and carlos[0]['evento'] == 'mensagem'  # agrupado no chamado
    assert len(_sino(hdw, 'ti:duda')) == 1  # Duda não atende nem segue: só o "novo"
    html = tec.cliente.get('/admin/notificacoes').get_data(as_text=True)
    assert 'Ainda não voltou' not in html and f'#{cid}' in html
    assert 'ti-sino-n' in tec.cliente.get('/admin').get_data(as_text=True)
    r = tec.cliente.get(f"/admin/notificacoes/{carlos[0]['id']}")
    assert r.status_code == 302 and r.location.endswith(f'/admin/chamado/{cid}')
    assert _sino(hdw, 'ti:carlos')[0]['lido_em']
    assert tec.cliente.get(f"/admin/notificacoes/{_sino(hdw, 'ti:duda')[0]['id']}").status_code == 404  # de outro


def test_preferencias_da_ti_e_resumo_diario(hdw, tec):
    with hdw.conexao() as conn:
        conn.execute("UPDATE usuarios SET email = 'carlos@empresa.exemplo' WHERE login = 'carlos'")
    r = tec.cliente.post('/admin/notificacoes', data={'_csrf': tec.token, 'acao': 'prefs', 'ev_novo_email': '1',
                                                      'ev_sla_interno': '1', 'resumo_diario': '1'})
    assert r.status_code == 302
    assert hdw.auditoria('conta.notificacoes')
    cid = _abrir(hdw)
    assert _sino(hdw, 'ti:carlos') == []  # desmarcou o sino do "novo"
    assert ('carlos@empresa.exemplo', ) in {(d,) for d, _ in hdw.correio.enviados}  # cópia no e-mail da conta
    with hdw.conexao() as conn:
        msgs = central.resumo_diario(conn, hdw.correio)
    assert len(msgs) == 1 and msgs[0][0] == 'carlos@empresa.exemplo' and '1 abertos' in msgs[0][1]
    assert f'#{cid}' not in msgs[0][2] or 'Fora do prazo' in msgs[0][2]


def test_resumo_diario_uma_vez_por_dia_no_horario(hdw, tec):
    from helpdesk import tarefas
    with hdw.conexao() as conn:
        conn.execute("UPDATE usuarios SET email = 'carlos@empresa.exemplo', notif_prefs = ? WHERE login = 'carlos'",
                     (json.dumps({'resumo_diario': True}),))
    cedo = datetime.now().astimezone().replace(hour=6, minute=0)
    tarefas.rodar_notificacoes_diarias(hdw.ext, cedo)
    assert not [a for _, a in hdw.correio.enviados if a.startswith('HelpDesk ')]
    tarefas.rodar_notificacoes_diarias(hdw.ext, cedo.replace(hour=8))
    tarefas.rodar_notificacoes_diarias(hdw.ext, cedo.replace(hour=9))
    assert len([a for _, a in hdw.correio.enviados if a.startswith('HelpDesk ')]) == 1


def test_alerta_imediato_so_para_estourado_ou_critico(hdw, tec):
    from helpdesk.servicos import alertas
    risco = _abrir(hdw, descricao='Mouse ruim')
    with hdw.conexao() as conn:  # "em risco" (não estourado), prioridade normal: só o sino
        conn.execute("UPDATE chamados SET sla_alertas = NULL, data_hora = datetime('now', '-150 minutes') "
                     'WHERE id = ?', (risco,))
        msgs = alertas.verificar(conn, hdw.correio, forcar=True)
    assert all(not getattr(m, 'urgente', False) for m in msgs)
    with hdw.conexao() as conn:
        conn.execute("UPDATE chamados SET data_hora = '2026-01-05 12:00:00', sla_alertas = NULL WHERE id = ?", (risco,))
        msgs = alertas.verificar(conn, hdw.correio, forcar=True)
    assert len(msgs) == 1 and msgs[0].urgente and msgs[0].evento == 'sla'


# ---------------------------------------------------------------- WhatsApp

def test_whatsapp_nunca_dispara_com_email_em_teste(pasta, monkeypatch):
    import http.client

    import apoio
    monkeypatch.setenv('WPP_MODO', 'enviar')
    monkeypatch.setenv('WPP_HELPDESK_TOKEN', 'x' * 40)
    hd = apoio.Contexto(pasta)  # EMAIL_MODO=log (conftest)

    def proibido(*a, **kw):
        raise AssertionError('tentou falar com o gateway em teste')
    monkeypatch.setattr(http.client, 'HTTPConnection', proibido)
    hd.colaborador(COLAB)
    _wpp(hd, COLAB)
    _enfileirar(hd, [_msg()])
    hd.processar_notificacoes()
    w = central.adaptadores(hd.ext)['wpp']
    assert w.efetivo == 'log' and len(w.registrados) == 1
    assert any('WPP_MODO=enviar com EMAIL_MODO' in a for a in hd.config.avisos())


def test_cliente_do_gateway_monta_o_pedido_e_classifica_erros(hdw, monkeypatch):
    enviados = []

    class Resp:
        def __init__(self, status, corpo):
            self.status, self._corpo = status, corpo

        def read(self, n):
            return self._corpo

    class Conexao:
        status = 200

        def __init__(self, host, porta, timeout):
            assert host == '127.0.0.1' and porta == 8091

        def request(self, metodo, caminho, body, headers):
            enviados.append((metodo, caminho, json.loads(body), headers))

        def getresponse(self):
            return Resp(Conexao.status, b'{"erro": "template n\\u00e3o aprovado"}')

        def close(self):
            pass
    import http.client
    monkeypatch.setattr(http.client, 'HTTPConnection', Conexao)
    w = canais.WhatsApp(hdw.config, 'smtp')
    w.modo, w.token = 'enviar', 'y' * 40
    n = {'id': 5, 'destino': '5511912345678', 'chamado_id': 7}
    partes = [{'assunto': 'Chamado #7', 'resumo': 'Nova resposta do TI.', 'nome': 'Ana Souza'}]
    assert w.enviar(n, partes) == 'enviado'
    metodo, caminho, corpo, headers = enviados[0]
    assert (metodo, caminho) == ('POST', canais.ROTA_GATEWAY) and headers['X-Painel-Token'] == 'y' * 40
    assert corpo['telefone'] == '5511912345678' and corpo['template']['parametros'] == ['Ana', '#7',
                                                                                         'Nova resposta do TI.']
    Conexao.status = 409
    with pytest.raises(canais.ErroCanal) as e:
        w.enviar(n, partes)
    assert not e.value.temporario and 'não aprovado' in str(e.value)
    Conexao.status = 503
    with pytest.raises(canais.ErroCanal) as e:
        w.enviar(n, partes)
    assert e.value.temporario
    w.url = 'http://203.0.113.5:8091'  # o token nunca sai da máquina
    with pytest.raises(canais.ErroCanal):
        w.enviar(n, partes)
    assert canais.telefone_valido('(11) 91234-5678') == '5511912345678' and canais.telefone_valido('123') is None


# ---------------------------------------------------------------- e-mail de entrada

def _email(remetente, assunto, texto, auth='mx.google.com; dkim=pass header.i=@empresa.exemplo header.s=g; '
           'spf=pass smtp.mailfrom=empresa.exemplo; dmarc=pass (p=NONE) header.from=empresa.exemplo', **cab):
    m = EmailMessage()
    m['From'] = f'Ana Souza <{remetente}>'
    m['To'] = 'suporte@empresa.exemplo'
    m['Subject'] = assunto
    if auth:
        m['Authentication-Results'] = auth
    for k, v in cab.items():
        m[k.replace('_', '-')] = v
    m.set_content(texto)
    return m.as_bytes()


@pytest.fixture
def hde(pasta, monkeypatch):
    import apoio
    monkeypatch.setenv('EMAIL_ENTRADA_MODO', 'ler')
    monkeypatch.setenv('EMAIL_ABRE_CHAMADO', '1')
    return apoio.Contexto(pasta)


def test_resposta_por_email_vira_mensagem_no_chamado(hde):
    hde.colaborador(COLAB, 'Ana')
    cid = _abrir(hde)
    assunto_enviado = [a for d, a in hde.correio.enviados if d == COLAB][0]
    token = central.token_assunto(hde.config)(cid, COLAB)
    assert token in assunto_enviado  # o token vai no assunto quando a leitura da caixa está ligada
    texto = 'Reiniciei e continua.\n\nEm qua., 12 de nov. de 2026 às 10:00, HelpDesk escreveu:\n> Recebemos seu chamado'
    d = entrada_email.processar_bruto(hde.ext, _email(COLAB, f'RE: {assunto_enviado}', texto))
    assert d.acao == 'responder'
    with hde.conexao() as conn:
        msgs = [r['texto'] for r in conn.execute('SELECT texto FROM mensagens WHERE chamado_id = ?', (cid,))]
    assert 'Reiniciei e continua.' in msgs and not any('Recebemos' in m for m in msgs)


@pytest.mark.parametrize('caso,bruto_kw,motivo', [
    ('token de outra pessoa', {'remetente': 'bia@empresa.exemplo'}, 'token'),
    ('sem autenticação', {'auth': None}, 'não autenticado'),
    ('dkim de outro domínio', {'auth': 'mx.google.com; dkim=pass header.i=@atacante.tld; dmarc=fail '
                                      'header.from=empresa.exemplo'}, 'não autenticado'),
    ('cabeçalho posto pelo remetente', {'auth': 'mx.atacante.tld; dkim=pass header.i=@empresa.exemplo; dmarc=pass '
                                                'header.from=empresa.exemplo'}, 'não autenticado'),
    ('resposta automática', {'Auto_Submitted': 'auto-replied'}, 'automática'),
    ('férias', {'assunto_extra': 'Resposta automática: '}, 'automática'),
])
def test_resposta_por_email_recusada(hde, caso, bruto_kw, motivo):
    hde.colaborador(COLAB, 'Ana')
    cid = _abrir(hde)
    token = central.token_assunto(hde.config)(cid, COLAB)
    remetente = bruto_kw.pop('remetente', COLAB)
    assunto = bruto_kw.pop('assunto_extra', 'RE: ') + f'Chamado #{cid} {token}'
    bruto = _email(remetente, assunto, 'texto', **bruto_kw)
    d = entrada_email.processar_bruto(hde.ext, bruto)
    assert d.acao == 'ignorar' and motivo in d.motivo, caso


def test_email_novo_abre_chamado_com_limites(hde):
    d = entrada_email.processar_bruto(hde.ext, _email('caio@empresa.exemplo', 'Impressora do RH', 'Não liga.'))
    assert d.acao == 'abrir'
    c = hde.chamado(hde.ultimo_id())
    assert c['origem'] == 'email' and 'Impressora do RH' in c['descricao'] and c['email'] == 'caio@empresa.exemplo'
    fora = entrada_email.processar_bruto(hde.ext, _email('x@gmail.com', 'Oi', 'teste'))
    assert fora.acao == 'ignorar' and 'domínio' in fora.motivo


def test_entrada_em_modo_log_nao_grava(pasta, monkeypatch):
    import apoio
    monkeypatch.setenv('EMAIL_ENTRADA_MODO', 'log')
    monkeypatch.setenv('EMAIL_ABRE_CHAMADO', '1')
    hd = apoio.Contexto(pasta)
    d = entrada_email.processar_bruto(hd.ext, _email('caio@empresa.exemplo', 'Impressora', 'Não liga.'))
    assert d.acao == 'abrir' and hd.ultimo_id() is None


# ---------------------------------------------------------------- exportação e saúde

def test_exportar_ranking_e_fila_em_csv_e_xlsx(hdw, tec):
    _abrir(hdw, descricao='=HYPERLINK("http://mal")')
    r = tec.cliente.get('/admin/chamados.csv?visao=todos')
    assert r.status_code == 200 and 'attachment' in r.headers['Content-Disposition']
    texto = r.data.decode('utf-8-sig')
    assert texto.splitlines()[0].startswith('Nº;') and "'=HYPERLINK" in texto
    r = tec.cliente.get('/admin/chamados.xlsx?visao=todos')
    assert r.status_code == 200 and r.mimetype.endswith('spreadsheetml.sheet')
    with zipfile.ZipFile(io.BytesIO(r.data)) as z:
        planilha = z.read('xl/worksheets/sheet1.xml').decode()
    assert 'Solicitante' in planilha and '&apos;=HYPERLINK' in planilha.replace("'", '&apos;')
    assert tec.cliente.get('/admin/ranking.xlsx?dias=30').status_code == 200
    assert tec.cliente.get('/admin/ranking.pdf').status_code == 404
    assert hdw.auditoria('relatorio.exportar')
    a = hdw.colaborador('ze@empresa.exemplo')
    assert a.cliente.get('/admin/chamados.csv').status_code in (302, 403)


def test_saude_para_o_painel(hdw):
    r = hdw.cliente().get('/saude')
    d = r.get_json()
    assert r.status_code == 200 and d['ok'] and d['banco'] == 'ok' and d['notificacoes']['pendentes'] == 0
    _enfileirar(hdw, [_msg()])
    d = hdw.cliente().get('/saude').get_json()
    assert d['notificacoes']['pendentes'] == 1 and COLAB not in json.dumps(d)


def test_anonimizar_pessoa_apaga_fila_e_sino(hdw):
    from helpdesk.db.repositorios import privacidade as repo_priv
    hdw.colaborador(COLAB)
    _wpp(hdw, COLAB)
    _enfileirar(hdw, [_msg()])
    assert len(_fila(hdw)) == 2 and _sino(hdw, f'colab:{COLAB}')
    with hdw.conexao() as conn:
        repo_priv.anonimizar_pessoa(conn, COLAB, 'anon-', '2026-11-12 00:00:00')
    assert _fila(hdw) == [] and _sino(hdw, f'colab:{COLAB}') == []


def test_exportar_fora_do_prazo_so_os_atrasados(hdw, tec):
    atrasado, em_dia = _abrir(hdw, descricao='Velho'), _abrir(hdw, descricao='Novo')
    with hdw.conexao() as conn:
        conn.execute("UPDATE chamados SET data_hora = '2026-01-05 12:00:00' WHERE id = ?", (atrasado,))
    texto = tec.cliente.get('/admin/chamados.csv?visao=atrasados').data.decode('utf-8-sig')
    ids = [ln.split(';')[0] for ln in texto.splitlines()[1:]]
    assert ids == [str(atrasado)] and str(em_dia) not in ids


def test_botao_do_email_nao_usa_link_escrito_pelo_usuario(hdw):
    _abrir(hdw, descricao='Veja o print em https://helpdesk-empresa.atacante.tld/chamado/123')
    hdw.processar_notificacoes()
    for dest, html in hdw.correio.html:
        botao = html.split('Abrir o chamado')[0].rsplit('href="', 1)[1]
        assert 'atacante.tld' not in botao, dest
        assert botao.startswith(('http://helpdesk.teste/chamado/', hdw.config.url_painel + '/admin/chamado/'))
