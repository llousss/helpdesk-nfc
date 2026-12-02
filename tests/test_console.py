"""Console do TI (fase 03): fila, assumir, responder/nota, concluir com solução, ações em massa, mesclar, dividir,
automação, incidentes, respostas prontas, filtros salvos, busca de texto completo, alertas e permissões."""
import json

import pytest

from helpdesk.seguranca import permissoes as P
from helpdesk.servicos import alertas, automacao, sla
from helpdesk.servicos.auditoria import SISTEMA


def _abrir(hd, descricao='Impressora não imprime', email='ana@empresa.exemplo', nome='Ana', **extra):
    dados = {'nome': nome, 'email': email, 'descricao': descricao}
    dados.update(extra)
    r = hd.cliente().post('/abrir-chamado', data=dados, content_type='multipart/form-data')
    assert r.status_code in (200, 302), r.data[:300]
    hd.resetar_limitador()
    return hd.ultimo_id()


@pytest.fixture
def tec(hd):
    hd.entrar()  # cria o admin (primeiro acesso)
    return hd.entrar_como('carlos', P.TECNICO, 'Carlos Lima')


@pytest.fixture
def adm(hd):
    hd.entrar()
    return hd.entrar_como('bia', P.ADMIN, 'Bia Admin')


def _post(cli, url, tok, **dados):
    return cli.post(url, data={'_csrf': tok, **dados})


# ---------------------------------------------------------------- fila

def test_fila_visoes_e_contagens(hd, tec):
    a, b = _abrir(hd), _abrir(hd, 'Sem internet', email='bia@empresa.exemplo')
    _post(tec.cliente, f'/admin/chamado/{a}/assumir', tec.token)
    html = tec.cliente.get('/admin?visao=meus').get_data(as_text=True)
    assert f'>#{a}<' in html and f'>#{b}<' not in html
    html = tec.cliente.get('/admin?visao=nao_atribuidos').get_data(as_text=True)
    assert f'>#{b}<' in html and f'>#{a}<' not in html
    parcial = tec.cliente.get('/admin?parcial=1').get_data(as_text=True)
    assert '<html' not in parcial and 'data-contagens' in parcial
    cont = json.loads(parcial.split("data-contagens='")[1].split("'")[0])
    assert cont['abertos'] == 2 and cont['meus'] == 1 and cont['nao_atribuidos'] == 1


def test_fila_filtros_combinaveis_e_quadro(hd, tec):
    a = _abrir(hd)
    b = _abrir(hd, 'Sem internet', email='bia@empresa.exemplo')
    _post(tec.cliente, f'/admin/chamado/{b}/prioridade', tec.token, prioridade='critica')
    html = tec.cliente.get('/admin?prioridade=critica').get_data(as_text=True)
    assert f'>#{b}<' in html and f'>#{a}<' not in html
    html = tec.cliente.get('/admin?prioridade=critica&tecnico=_nenhum&status=Pendente').get_data(as_text=True)
    assert f'>#{b}<' in html
    html = tec.cliente.get('/admin?modo=quadro').get_data(as_text=True)
    assert 'data-soltar="Pendente"' in html and f'data-id="{a}"' in html
    assert tec.cliente.get('/admin?status=Inexistente&prioridade=zzz&visao=hack').status_code == 200


def test_busca_texto_completo_acha_conversa_e_ignora_acento(hd, tec):
    a = _abrir(hd, 'Computador travando')
    _abrir(hd, 'Outra coisa', email='bia@empresa.exemplo')
    _post(tec.cliente, f'/admin/chamado/{a}/responder', tec.token, texto='Trocamos a memória RAM', interna='1')
    html = tec.cliente.get('/admin?visao=todos&q=memoria').get_data(as_text=True)
    assert f'>#{a}<' in html and 'Outra coisa' not in html
    assert f'>#{a}<' in tec.cliente.get('/admin?visao=todos&q=travand').get_data(as_text=True)  # prefixo


def test_sse_manda_eventos_novos(hd, tec):
    r = tec.cliente.get('/admin/eventos?desde=0')
    assert r.mimetype == 'text/event-stream'
    _abrir(hd)
    corpo = tec.cliente.get('/admin/eventos?desde=0').get_data(as_text=True)
    assert 'event: chamados' in corpo and '"tipo": "novo"' in corpo


def test_filtro_salvo_por_pessoa(hd, tec):
    r = _post(tec.cliente, '/admin/filtros', tec.token, nome='Críticos', consulta='prioridade=critica&lixo=1')
    assert r.status_code == 302
    with hd.conexao() as conn:
        f = conn.execute('SELECT * FROM filtros_salvos').fetchone()
    assert f['login'] == 'carlos' and f['consulta'] == 'prioridade=critica'  # parâmetro estranho some
    outro = hd.entrar_como('dani', P.TECNICO)
    assert 'Críticos' not in outro.cliente.get('/admin').get_data(as_text=True)
    assert 'Críticos' in tec.cliente.get('/admin').get_data(as_text=True)
    _post(outro.cliente, f'/admin/filtros/{f["id"]}/excluir', outro.token)  # não é dele: não apaga
    with hd.conexao() as conn:
        assert conn.execute('SELECT COUNT(*) FROM filtros_salvos').fetchone()[0] == 1


# ---------------------------------------------------------------- tela do chamado

def test_assumir_responder_nota_e_concluir(hd, tec):
    cid = _abrir(hd)
    r = tec.cliente.post(f'/admin/chamado/{cid}/assumir', data={'_csrf': tec.token}, headers={'X-HD-Fetch': '1'})
    assert r.get_json()['ok']
    c = hd.chamado(cid)
    assert c['responsavel'] == 'carlos' and c['status'] == 'Em Andamento' and c['primeira_resposta_em']
    _post(tec.cliente, f'/admin/chamado/{cid}/responder', tec.token, texto='Já estou indo', interna='0')
    _post(tec.cliente, f'/admin/chamado/{cid}/responder', tec.token, texto='Toner da marca X', interna='1')
    html = tec.cliente.get(f'/admin/chamado/{cid}').get_data(as_text=True)
    assert 'Resposta ao colaborador' in html and 'Nota interna' in html
    # concluir sem solução: recusado (padrão das Configurações)
    r = tec.cliente.post(f'/status/{cid}', data={'_csrf': tec.token, 'status': 'Concluído'},
                         headers={'X-HD-Fetch': '1'})
    assert r.status_code == 400 and 'solução' in r.get_json()['msg']
    assert hd.chamado(cid)['status'] == 'Em Andamento'
    _post(tec.cliente, f'/status/{cid}', tec.token, status='Concluído', solucao='Toner trocado',
          causa='Defeito de hardware')
    c = hd.chamado(cid)
    assert c['status'] == 'Concluído' and c['solucao'] == 'Toner trocado' and c['causa'] == 'Defeito de hardware'
    assert any('resolvido' in a.lower() or 'conclu' in a.lower() for _, a in hd.correio.enviados)


def test_concluir_pela_resposta_pede_causa_valida(hd, tec):
    cid = _abrir(hd)
    r = _post(tec.cliente, f'/admin/chamado/{cid}/responder', tec.token, texto='Reinstalei o driver', interna='0',
              status_depois='Concluído', causa='Causa inventada')
    assert r.status_code == 302 and hd.chamado(cid)['status'] == 'Pendente'
    _post(tec.cliente, f'/admin/chamado/{cid}/responder', tec.token, texto='Reinstalei o driver', interna='0',
          status_depois='Concluído', causa='Sistema / software', tempo_min='25')
    c = hd.chamado(cid)
    assert c['status'] == 'Concluído' and c['solucao'] == 'Reinstalei o driver' and c['causa'] == 'Sistema / software'
    with hd.conexao() as conn:
        assert conn.execute('SELECT minutos FROM tempo_gasto WHERE chamado_id = ?', (cid,)).fetchone()[0] == 25


def test_artigo_a_partir_da_solucao(hd, tec):
    cid = _abrir(hd, 'Papel atolado na Brother')
    r = _post(tec.cliente, f'/status/{cid}', tec.token, status='Concluído', solucao='Abrir a tampa\nTirar o papel',
              artigo='1')
    assert '/admin/conhecimento/' in r.location
    with hd.conexao() as conn:
        a = conn.execute('SELECT * FROM artigos ORDER BY id DESC').fetchone()
    assert a['titulo'] == 'Papel atolado na Brother' and a['publicado'] == 0 and 'Tirar o papel' in a['passos']


def test_prioridade_manual_e_categoria(hd, tec):
    cid = _abrir(hd)
    _post(tec.cliente, f'/admin/chamado/{cid}/prioridade', tec.token, prioridade='alta')
    _post(tec.cliente, f'/admin/chamado/{cid}/categoria', tec.token, categoria='impressora')
    c = hd.chamado(cid)
    assert (c['prioridade'], c['prioridade_manual'], c['categoria']) == ('alta', 1, 'impressora')
    assert _post(tec.cliente, f'/admin/chamado/{cid}/prioridade', tec.token, prioridade='urgentissima').status_code == 302
    assert hd.chamado(cid)['prioridade'] == 'alta'


def test_seguir_tempo_e_macros_com_variaveis(hd, tec):
    hd.cadastrar(hd.entrar(), nome='Impressora Brother')
    cid = _abrir(hd, nome='Ana Paula')
    _post(tec.cliente, f'/admin/chamado/{cid}/seguir', tec.token, seguir='1')
    assert f'>#{cid}<' in tec.cliente.get('/admin?visao=seguindo').get_data(as_text=True)
    _post(tec.cliente, f'/admin/chamado/{cid}/tempo', tec.token, minutos='15', nota='diagnóstico')
    _post(tec.cliente, f'/admin/chamado/{cid}/tempo', tec.token, minutos='0')  # inválido: ignorado
    with hd.conexao() as conn:
        assert conn.execute('SELECT SUM(minutos) FROM tempo_gasto').fetchone()[0] == 15
    _post(tec.cliente, '/admin/respostas', tec.token, titulo='Saudação', texto='Olá, {primeiro_nome}! Chamado {numero}.')
    html = tec.cliente.get(f'/admin/chamado/{cid}').get_data(as_text=True)
    assert f'Olá, Ana! Chamado #{cid}.' in html  # variáveis trocadas no servidor
    assert 'Pedir mais detalhes' in html  # resposta da equipe (migração)


def test_macro_da_equipe_so_admin_edita(hd, tec, adm):
    with hd.conexao() as conn:
        mid = conn.execute('SELECT id FROM macros WHERE dono IS NULL').fetchone()[0]
    _post(tec.cliente, f'/admin/respostas/{mid}', tec.token, titulo='Mudado', texto='x' * 10)
    with hd.conexao() as conn:
        assert conn.execute('SELECT titulo FROM macros WHERE id = ?', (mid,)).fetchone()[0] != 'Mudado'
    _post(adm.cliente, f'/admin/respostas/{mid}', adm.token, titulo='Mudado', texto='x' * 10)
    with hd.conexao() as conn:
        assert conn.execute('SELECT titulo FROM macros WHERE id = ?', (mid,)).fetchone()[0] == 'Mudado'


# ---------------------------------------------------------------- mesclar e dividir

def test_mesclar_leva_mais_um_e_conversa_para_o_principal(hd, tec):
    p = _abrir(hd, 'ERP fora', email='ana@empresa.exemplo', nome='Ana')
    d1 = _abrir(hd, 'ERP não abre', email='bia@empresa.exemplo', nome='Bia')
    d2 = _abrir(hd, 'ERP caiu', email='ana@empresa.exemplo', nome='Ana')  # mesma pessoa do principal
    _post(tec.cliente, f'/admin/chamado/{d1}/responder', tec.token, texto='Conversa do duplicado', interna='1')
    r = tec.cliente.post('/admin/fila/massa', data={'_csrf': tec.token, 'acao': 'mesclar', 'principal': p,
                                                    'ids': [p, d1, d2]}, headers={'X-HD-Fetch': '1'})
    assert r.get_json()['ok'], r.get_json()
    principal = hd.chamado(p)
    assert [x['nome'] for x in principal['mais_um']] == ['Bia']  # a Ana já era a dona: não duplica
    for d in (d1, d2):
        c = hd.chamado(d)
        assert c['mesclado_em'] == p and c['status'] == 'Concluído' and c['fechado_em']
    html = tec.cliente.get(f'/admin/chamado/{p}').get_data(as_text=True)
    assert 'Conversa do duplicado' in html and f'do #{d1}' in html and 'ERP não abre' in html
    # não junta de novo, nem num principal que já foi juntado
    r = tec.cliente.post(f'/admin/chamado/{d1}/mesclar', data={'_csrf': tec.token, 'principal': p},
                         headers={'X-HD-Fetch': '1'})
    assert r.status_code == 400
    r = tec.cliente.post(f'/admin/chamado/{p}/mesclar', data={'_csrf': tec.token, 'principal': d1},
                         headers={'X-HD-Fetch': '1'})
    assert r.status_code == 400
    assert hd.auditoria('chamado.mesclar')


def test_mesclar_dispara_regra_de_pessoas(hd, tec):
    p = _abrir(hd, 'Wi-Fi caiu', email='a@empresa.exemplo', nome='A')
    outros = [_abrir(hd, 'Sem wifi', email=f'x{i}@empresa.exemplo', nome=f'X{i}') for i in range(2)]
    _post(tec.cliente, f'/admin/chamado/{p}/mesclar', tec.token, juntar=', '.join(map(str, outros)))
    c = hd.chamado(p)
    assert len(c['mais_um']) == 2 and c['prioridade'] == 'alta'  # regra padrão "3 ou mais pessoas"
    assert 'Regra' in c['prioridade_motivo']


def test_dividir_cria_chamado_da_mesma_pessoa(hd, tec):
    cid = _abrir(hd, 'Impressora e também acesso à pasta')
    r = _post(tec.cliente, f'/admin/chamado/{cid}/dividir', tec.token, descricao='Acesso à pasta do Financeiro',
              categoria='acesso')
    novo = int(r.location.rsplit('/', 1)[1])
    n = hd.chamado(novo)
    assert (n['email'], n['categoria'], n['dividido_de'], n['responsavel']) == (
        'ana@empresa.exemplo', 'acesso', cid, 'carlos')
    assert _post(tec.cliente, f'/admin/chamado/{cid}/dividir', tec.token, descricao='').status_code == 302


# ---------------------------------------------------------------- ações em massa

def test_massa_atribuir_status_e_prioridade(hd, tec):
    ids = [_abrir(hd, f'P{i}', email=f'p{i}@empresa.exemplo') for i in range(3)]
    _post(tec.cliente, '/admin/fila/massa', tec.token, acao='atribuir', responsavel='carlos', ids=ids)
    assert all(hd.chamado(i)['responsavel'] == 'carlos' for i in ids)
    _post(tec.cliente, '/admin/fila/massa', tec.token, acao='prioridade', prioridade='baixa', ids=ids[:2])
    assert [hd.chamado(i)['prioridade'] for i in ids] == ['baixa', 'baixa', 'normal']
    r = tec.cliente.post('/admin/fila/massa', data={'_csrf': tec.token, 'acao': 'status', 'status': 'Concluído',
                                                    'ids': ids}, headers={'X-HD-Fetch': '1'})
    assert r.status_code == 400  # sem solução
    _post(tec.cliente, '/admin/fila/massa', tec.token, acao='status', status='Concluído', solucao='Resolvido no lote',
          ids=ids)
    assert all(hd.chamado(i)['status'] == 'Concluído' for i in ids)
    r = tec.cliente.post('/admin/fila/massa', data={'_csrf': tec.token, 'acao': 'atribuir', 'responsavel': 'fantasma',
                                                    'ids': ids}, headers={'X-HD-Fetch': '1'})
    assert r.status_code == 400


# ---------------------------------------------------------------- automação

def test_regra_categoria_atribui_e_explica(hd, tec, adm):
    r = _post(adm.cliente, '/admin/regras', adm.token, nome='Impressoras com o Carlos', categoria='impressora',
              responsavel='carlos')
    assert r.status_code == 302
    a = hd.colaborador('ze@empresa.exemplo')
    a.cliente.post('/abrir-chamado', data={'_csrf': a.token, 'categoria': 'impressora', 'descricao': 'Não imprime'},
                   content_type='multipart/form-data')
    cid = hd.ultimo_id()
    assert hd.chamado(cid)['responsavel'] == 'carlos'
    html = tec.cliente.get(f'/admin/chamado/{cid}').get_data(as_text=True)
    assert 'Impressoras com o Carlos' in html and 'por quê' in html.lower()
    # nota da automação é interna: o colaborador não vê
    assert 'Impressoras com o Carlos' not in a.cliente.get(f'/chamado/{cid}').get_data(as_text=True)


def test_regra_nao_baixa_prioridade_nem_mexe_na_manual(hd, tec):
    with hd.conexao() as conn:
        conn.execute("INSERT INTO regras (nome, condicoes, acoes, criado_em) VALUES ('Baixa tudo', "
                     "'{\"palavras\": [\"impressora\"]}', '{\"prioridade\": \"baixa\"}', '2026-01-01')")
    cid = _abrir(hd)
    assert hd.chamado(cid)['prioridade'] == 'normal'  # só sobe
    _post(tec.cliente, f'/admin/chamado/{cid}/prioridade', tec.token, prioridade='baixa')
    for i in range(3):
        hd.cliente().post(f'/chamado/{cid}/mais-um')  # sem login: ignorado
    with hd.conexao() as conn:
        for i in range(3):
            conn.execute("INSERT INTO chamado_mais_um (chamado_id, nome, email, data_hora) VALUES (?, ?, ?, "
                         "'2026-01-01')", (cid, f'P{i}', f'p{i}@x.com'))
        automacao.avaliar(conn, cid)
    assert hd.chamado(cid)['prioridade'] == 'baixa'  # ajuste manual vence a regra "3+ pessoas"


def test_regra_age_uma_vez_e_condicao_desconhecida_nao_age(hd):
    from helpdesk.servicos.automacao import bate
    assert bate({'inexistente': 1}, {'mais_um': []}, None, None) == (False, '')
    assert bate({}, {'mais_um': []}, None, None)[0] is False
    cid = _abrir(hd)
    with hd.conexao() as conn:
        conn.execute("INSERT INTO regras (nome, condicoes, acoes, criado_em) VALUES ('Crítico', "
                     "'{\"palavras\": [\"imprime\"]}', '{\"prioridade\": \"critica\"}', '2026-01-01')")
        assert automacao.avaliar(conn, cid) == ['prioridade Crítica']
        assert automacao.avaliar(conn, cid) == []


def test_formulario_de_regra_valida(hd, adm):
    from werkzeug.datastructures import MultiDict
    with pytest.raises(automacao.Erro):
        automacao.ler_form(MultiDict({'nome': 'Sem condição', 'prioridade': 'alta'}), [])
    with pytest.raises(automacao.Erro):
        automacao.ler_form(MultiDict({'nome': 'Sem ação', 'categoria': 'email'}), [])
    with pytest.raises(automacao.Erro):
        automacao.ler_form(MultiDict({'nome': 'Fantasma', 'categoria': 'email', 'responsavel': 'x'}), ['bia'])
    nome, cond, acoes, _ = automacao.ler_form(MultiDict({'nome': 'Regra ok', 'pessoas_min': '3', 'palavras': 'a, b',
                                                         'prioridade': 'alta'}), [])
    assert cond == {'pessoas_min': 3, 'palavras': ['a', 'b']} and acoes == {'prioridade': 'alta'}


# ---------------------------------------------------------------- incidentes

def test_incidente_com_equipamento_resolve_todos(hd, tec):
    tok = hd.entrar()
    cod = hd.cadastrar(tok)
    ids = [_abrir(hd, 'ERP fora', email=f'u{i}@empresa.exemplo', nome=f'U{i}') for i in range(2)]
    _post(tec.cliente, '/admin/avisos', tec.token, titulo='ERP fora do ar', nivel='critico', publico='1',
          publico_campo='1', equipamentos=f'{cod}, NAO-EXISTE')
    with hd.conexao() as conn:
        assert conn.execute('SELECT COUNT(*) FROM avisos').fetchone()[0] == 0  # código inválido: recusa
    _post(tec.cliente, '/admin/avisos', tec.token, titulo='ERP fora do ar', nivel='critico', publico='1',
          publico_campo='1', equipamentos=cod)
    with hd.conexao() as conn:
        aviso_id = conn.execute('SELECT id FROM avisos').fetchone()[0]
    assert 'ERP fora do ar' in hd.cliente().get(f'/e/{cod}').get_data(as_text=True)  # etiqueta mostra
    _post(tec.cliente, '/admin/fila/massa', tec.token, acao='incidente', aviso_id=aviso_id, ids=ids)
    antes = len(hd.correio.enviados)
    _post(tec.cliente, f'/admin/avisos/{aviso_id}', tec.token, acao='resolver', texto='Servidor reiniciado, voltou.')
    for i in ids:
        c = hd.chamado(i)
        assert c['status'] == 'Concluído' and c['solucao'] == 'Servidor reiniciado, voltou.'
    assert len(hd.correio.enviados) - antes == 2  # um e-mail de conclusão por pessoa
    assert 'ERP fora do ar' not in hd.cliente().get(f'/e/{cod}').get_data(as_text=True)


def test_incidente_interno_nao_aparece_no_portal(hd, tec):
    _post(tec.cliente, '/admin/avisos', tec.token, titulo='Trocando o switch do 2º andar', nivel='info',
          publico_campo='1')
    a = hd.colaborador('ze@empresa.exemplo')
    assert 'Trocando o switch' not in a.cliente.get('/').get_data(as_text=True)
    assert 'só o TI' in tec.cliente.get('/admin/avisos').get_data(as_text=True)


# ---------------------------------------------------------------- alertas (sem spam)

def test_alertas_agrupados_e_uma_vez_por_estagio(hd):
    ids = [_abrir(hd, f'P{i}', email=f'p{i}@empresa.exemplo') for i in range(3)]
    with hd.conexao() as conn:  # abertos há 10 dias úteis: estouram resposta e resolução
        conn.execute("UPDATE chamados SET data_hora = '2026-01-05 12:00:00'")
    with hd.conexao() as conn:
        msgs = alertas.verificar(conn, hd.correio, forcar=True)
    assert len(msgs) == 1  # um e-mail só, para o TI
    dest, assunto, corpo = msgs[0]
    assert dest == hd.config.email_admin and all(f'#{i}' in corpo for i in ids)
    with hd.conexao() as conn:
        assert alertas.verificar(conn, hd.correio, forcar=True) == []  # mesmo estágio: não repete
        assert alertas.verificar(conn, hd.correio) == []  # trava de 5 min
    with hd.conexao() as conn:  # mudou a prioridade: os prazos mudaram, pode avisar de novo
        conn.execute("UPDATE chamados SET sla_alertas = NULL WHERE id = ?", (ids[0],))
        msgs = alertas.verificar(conn, hd.correio, forcar=True)
    assert len(msgs) == 1 and f'#{ids[0]}' in msgs[0][2] and f'#{ids[1]}' not in msgs[0][2]


def test_kpis_mostram_atrasados(hd, tec):
    cid = _abrir(hd)
    with hd.conexao() as conn:
        conn.execute("UPDATE chamados SET data_hora = '2026-01-05 12:00:00' WHERE id = ?", (cid,))
    html = tec.cliente.get('/admin?visao=atrasados').get_data(as_text=True)
    assert f'>#{cid}<' in html and 'atrasada' in html


# ---------------------------------------------------------------- configurações e permissões técnico × admin

def test_tecnico_nao_mexe_em_configuracoes_nem_regras(hd, tec, adm):
    for url in ('/admin/configuracoes', '/admin/regras'):
        assert tec.cliente.get(url).status_code == 403
        assert _post(tec.cliente, url, tec.token, secao='causas', causas='x').status_code == 403
        assert adm.cliente.get(url).status_code == 200
    assert _post(tec.cliente, '/admin/regras/1/estado', tec.token, acao='desativar').status_code == 403
    assert _post(tec.cliente, '/delete/1', tec.token).status_code == 403


def test_admin_configura_horario_feriado_politica_e_conclusao(hd, adm):
    _post(adm.cliente, '/admin/configuracoes', adm.token, secao='expediente', dias=['0', '1', '2', '3', '4', '5'],
          inicio='07:00', fim='17:00', almoco_inicio='', almoco_fim='')
    _post(adm.cliente, '/admin/configuracoes', adm.token, secao='feriado', data='2026-12-25', nome='Natal')
    _post(adm.cliente, '/admin/configuracoes', adm.token, secao='politica', prioridade='alta', categoria='impressora',
          resposta='30min', resolucao='2h30')
    _post(adm.cliente, '/admin/configuracoes', adm.token, secao='conclusao')  # nada marcado: solução opcional
    r = _post(adm.cliente, '/admin/configuracoes', adm.token, secao='politica', prioridade='alta', resposta='4h',
              resolucao='1h')
    assert r.status_code == 302  # resolução menor que resposta: recusado com aviso
    from helpdesk.db.repositorios import console as repo_console
    from helpdesk.servicos import configuracoes
    with hd.conexao() as conn:
        exp = configuracoes.expediente(conn)
        pols = repo_console.politicas(conn)
    assert exp.dias == frozenset({0, 1, 2, 3, 4, 5}) and exp.intervalos == ((420, 1020),)
    assert exp.feriados and sla.politica(pols, 'alta', 'impressora')['resolucao_min'] == 150
    assert sla.politica(pols, 'alta', '')['resposta_min'] == 60  # o padrão não mudou
    cid = _abrir(hd)
    _post(adm.cliente, f'/status/{cid}', adm.token, status='Concluído')
    assert hd.chamado(cid)['status'] == 'Concluído'  # solução agora é opcional
    assert hd.auditoria('config.expediente') and hd.auditoria('config.sla')


def test_minutos_de_prazo():
    from helpdesk.servicos.configuracoes import Erro, minutos_de
    assert [minutos_de(x) for x in ('30min', '4h', '1h30', '90')] == [30, 240, 90, 90]
    with pytest.raises(Erro):
        minutos_de('duas horas')


def test_auditoria_das_acoes_do_console(hd, tec):
    cid = _abrir(hd)
    _post(tec.cliente, f'/admin/chamado/{cid}/assumir', tec.token)
    _post(tec.cliente, f'/admin/chamado/{cid}/prioridade', tec.token, prioridade='alta')
    acoes = {a['acao'] for a in hd.auditoria()}
    assert {'chamado.atribuir', 'chamado.status', 'chamado.prioridade'} <= acoes
    assert SISTEMA.usuario == 'sistema'


def test_assumir_nao_tira_chamado_de_outro_tecnico_sem_confirmar(hd, tec):
    cid = _abrir(hd)
    _post(tec.cliente, f'/admin/chamado/{cid}/assumir', tec.token)
    dani = hd.entrar_como('dani', P.TECNICO, 'Dani Souza')
    r = dani.cliente.post(f'/admin/chamado/{cid}/assumir', data={'_csrf': dani.token}, headers={'X-HD-Fetch': '1'})
    assert r.status_code == 400 and 'Carlos Lima' in r.get_json()['msg']
    assert hd.chamado(cid)['responsavel'] == 'carlos'
    _post(dani.cliente, f'/admin/chamado/{cid}/assumir', dani.token, forcar='1')  # confirmou na tela
    assert hd.chamado(cid)['responsavel'] == 'dani'


def test_reabrir_pela_ti_conta_e_libera_alertas(hd, tec):
    cid = _abrir(hd)
    _post(tec.cliente, f'/status/{cid}', tec.token, status='Concluído', solucao='feito')
    with hd.conexao() as conn:
        conn.execute("UPDATE chamados SET sla_alertas = 'resolucao:estourado' WHERE id = ?", (cid,))
    _post(tec.cliente, f'/status/{cid}', tec.token, status='Em Andamento')
    c = hd.chamado(cid)
    assert (c['status'], c['reaberturas'], c['sla_alertas']) == ('Em Andamento', 1, None)
