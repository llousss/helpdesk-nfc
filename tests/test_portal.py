"""Portal do colaborador (fase 02): entrada por código, acesso só aos próprios chamados, nota interna, conversa,
reabrir/avaliar, anexos verificados pelo conteúdo, base de conhecimento, avisos e preferências."""
import io
import re
from datetime import UTC, datetime, timedelta

from conftest import JPEG

from helpdesk.servicos import acesso, portal

ANA, BIA = 'ana.souza@empresa.exemplo', 'bia.lima@empresa.exemplo'
MP4 = b'\x00\x00\x00\x18ftypmp42' + b'0' * 200


def _abrir(cli, tok, descricao='Impressora não imprime', categoria='impressora', **extra):
    dados = {'_csrf': tok, 'descricao': descricao, 'categoria': categoria}
    dados.update(extra)
    return cli.post('/abrir-chamado', data=dados, content_type='multipart/form-data')


def _id(r):
    return int(re.search(r'/chamado/(\d+)', r.location).group(1))


def _ti_responder(hd, tok, cid, texto, **extra):
    dados = {'_csrf': tok, 'texto': texto, 'interna': '0'}
    dados.update(extra)
    return hd.c.post(f'/admin/chamado/{cid}/responder', data=dados, content_type='multipart/form-data')


# ---------------------------------------------------------------- entrar por código

def test_entrar_por_codigo_do_comeco_ao_fim(hd):
    cli = hd.cliente()
    cli.get('/entrar')
    with cli.session_transaction() as s:
        tok = s['_csrf']
    r = cli.post('/entrar', data={'_csrf': tok, 'email': 'Ana.Souza'})
    assert r.status_code == 200 and 'Digite o código' in r.get_data(as_text=True)
    codigo = hd.codigo_do_log(ANA)
    assert codigo and len(codigo) == 6
    with hd.conexao() as conn:  # só o HMAC fica no banco
        linha = conn.execute('SELECT hash FROM codigos_acesso WHERE email = ?', (ANA,)).fetchone()
        assert codigo not in linha['hash'] and len(linha['hash']) == 64
    with cli.session_transaction() as s:
        tok = s['_csrf']
    r = cli.post('/entrar/codigo', data={'_csrf': tok, 'email': ANA, 'codigo': codigo})
    assert r.status_code == 302 and '/bem-vindo' in r.location  # 1º acesso confere nome e setor
    cli.get('/bem-vindo')
    r = cli.post('/bem-vindo', data={'_csrf': _tok(cli), 'nome': 'Ana Souza', 'setor': 'Faturamento'})
    assert r.status_code == 302 and r.location.endswith('/meus-chamados')
    assert cli.get('/meus-chamados').status_code == 200
    # o código só vale uma vez
    r = hd.cliente().post('/entrar/codigo', data={'email': ANA, 'codigo': codigo})
    assert r.status_code in (400, 410)
    assert [a['acao'] for a in hd.auditoria() if a['acao'].startswith('colaborador.')] == \
        ['colaborador.criar', 'colaborador.entrar', 'colaborador.perfil']


def _tok(cli):
    with cli.session_transaction() as s:
        return s.get('_csrf')


def _pedir(hd, conn, email=ANA, ip='1.1.1.1', agora=None):
    return acesso.gerar_codigo(conn, hd.config.secret_key, email, ip, agora)


def test_codigo_errado_gasta_tentativa_e_esgota(hd):
    with hd.conexao() as conn:
        certo = _pedir(hd, conn)
    errado = '000000' if certo != '000000' else '111111'
    resultados = []
    for _ in range(acesso.TENTATIVAS):
        with hd.conexao() as conn:  # cada tentativa em uma transação (como a rota): a contagem persiste
            resultados.append(acesso.conferir_codigo(conn, hd.config.secret_key, ANA, errado))
    assert resultados == [acesso.ERRADO] * (acesso.TENTATIVAS - 1) + [acesso.ESGOTADO]
    with hd.conexao() as conn:  # nem o certo vale depois de esgotar
        assert acesso.conferir_codigo(conn, hd.config.secret_key, ANA, certo) == acesso.VENCIDO
    assert len(hd.auditoria('colaborador.codigo_errado')) == acesso.TENTATIVAS


def test_codigo_expirado_e_novo_invalida_o_anterior(hd):
    antes = datetime.now(UTC) - timedelta(minutes=acesso.CODIGO_MINUTOS + 1)
    with hd.conexao() as conn:
        velho = _pedir(hd, conn, agora=antes)
    with hd.conexao() as conn:
        assert acesso.conferir_codigo(conn, hd.config.secret_key, ANA, velho) == acesso.VENCIDO
    with hd.conexao() as conn:
        primeiro = _pedir(hd, conn, agora=datetime.now(UTC) - timedelta(minutes=2))
        segundo = _pedir(hd, conn)
    with hd.conexao() as conn:
        if primeiro != segundo:
            assert acesso.conferir_codigo(conn, hd.config.secret_key, ANA, primeiro) == acesso.ERRADO
        assert acesso.conferir_codigo(conn, hd.config.secret_key, ANA, segundo) == acesso.CERTO


def test_limites_do_pedido_de_codigo(hd):
    import pytest
    with hd.conexao() as conn:
        _pedir(hd, conn)
        with pytest.raises(acesso.Erro, match='Aguarde'):
            _pedir(hd, conn)
    base = datetime.now(UTC) - timedelta(minutes=50)
    with hd.conexao() as conn:
        for i in range(acesso.PEDIDOS_HORA_EMAIL):
            try:
                _pedir(hd, conn, BIA, agora=base + timedelta(minutes=2 * i))
            except acesso.Erro:
                break
        with pytest.raises(acesso.Erro, match='Muitos pedidos'):
            _pedir(hd, conn, BIA)


def test_so_email_da_empresa_por_padrao_e_externo_opcional(hd):
    import pytest
    doms = ['empresa.exemplo']
    assert acesso.normalizar_email('Ana.Souza', doms) == ANA
    for ruim in ('ana@gmail.com', 'ana souza', '', '../x', 'a..b'):
        with pytest.raises(acesso.Erro):
            acesso.normalizar_email(ruim, doms)
    # externo (≈1% sem e-mail da empresa): só e-mail completo e bem formado; nome.sobrenome continua virando @empresa.exemplo
    assert acesso.normalizar_email('Joao.Silva@Gmail.com', doms, externo=True) == 'joao.silva@gmail.com'
    assert acesso.normalizar_email('ana.souza', doms, externo=True) == ANA
    for ruim in ('joao@gmail', 'joao@-x.com', 'jo ao@gmail.com', 'joao@@gmail.com', 'a..b@gmail.com'):
        with pytest.raises(acesso.Erro):
            acesso.normalizar_email(ruim, doms, externo=True)


def test_entrar_com_email_de_fora_e_receber_avisos(hd):
    externo = 'joao.terceiro@gmail.com'
    cli = hd.cliente()
    html = cli.get('/entrar').get_data(as_text=True)
    assert 'Não tenho e-mail @empresa.exemplo' in html
    assert 'nome@exemplo.com' in cli.get('/entrar?externo=1').get_data(as_text=True)
    r = cli.post('/entrar', data={'_csrf': _tok(cli), 'email': externo, 'externo': '1'})
    assert r.status_code == 200 and 'Digite o código' in r.get_data(as_text=True)
    codigo = hd.codigo_do_log(externo)
    assert codigo  # o código vai mesmo fora de EMAIL_DOMINIOS
    r = cli.post('/entrar/codigo', data={'_csrf': _tok(cli), 'email': externo, 'codigo': codigo})
    assert r.status_code == 302 and '/bem-vindo' in r.location
    # chamado antigo aberto com esse e-mail aparece, e a conta passa a receber os avisos do chamado
    hd.c.post('/abrir-chamado', data={'nome': 'João', 'email': externo, 'descricao': 'Sem acesso ao ERP'})
    cid = hd.ultimo_id()
    tok = hd.entrar()
    hd.correio.enviados.clear()
    _ti_responder(hd, tok, cid, 'Liberado, tente de novo')
    assert externo in [d for d, _ in hd.correio.enviados]


def test_email_de_fora_sem_conta_continua_sem_aviso_e_opcao_desligavel(hd, pasta, monkeypatch):
    hd.correio.enviados.clear()
    hd.c.post('/abrir-chamado', data={'nome': 'X', 'email': 'alguem@externo.com', 'descricao': 'teste'})
    assert 'alguem@externo.com' not in [d for d, _ in hd.correio.enviados]  # formulário público não vira disparador
    import apoio
    monkeypatch.setenv('PORTAL_EMAIL_EXTERNO', '0')
    hd2 = apoio.Contexto(pasta)
    cli = hd2.cliente()
    assert 'Não tenho e-mail' not in cli.get('/entrar').get_data(as_text=True)
    r = cli.post('/entrar', data={'_csrf': _tok(cli), 'email': 'joao@gmail.com'})
    assert r.status_code == 400 and 'e-mail da empresa' in r.get_data(as_text=True)


def test_sessao_cai_ao_sair_de_todos(hd):
    a = hd.colaborador(ANA)
    assert a.cliente.get('/meus-chamados').status_code == 200
    with hd.conexao() as conn:
        conn.execute('UPDATE colaboradores SET versao = versao + 1 WHERE email = ?', (ANA,))
    r = a.cliente.get('/meus-chamados')
    assert r.status_code == 302 and '/entrar' in r.location


# ---------------------------------------------------------------- acesso só ao que é seu

def test_colaborador_a_nao_ve_nada_de_b(hd):
    a, b = hd.colaborador(ANA), hd.colaborador(BIA)
    cid = _id(_abrir(a.cliente, a.token, 'Segredo da Ana: senha do banco', **{'anexos[]': (io.BytesIO(JPEG), 'print.jpg')}))
    with hd.conexao() as conn:
        anexo_id = conn.execute('SELECT id FROM anexos WHERE chamado_id = ?', (cid,)).fetchone()[0]
    assert a.cliente.get(f'/chamado/{cid}').status_code == 200
    assert a.cliente.get(f'/chamado/{cid}/anexo/{anexo_id}').status_code == 200
    # B tenta tudo trocando o id na URL: sempre 404 (nem confirma que existe)
    for url in (f'/chamado/{cid}', f'/chamado/{cid}/estado', f'/chamado/{cid}/anexo/{anexo_id}'):
        assert b.cliente.get(url).status_code == 404, url
    for url, dados in ((f'/chamado/{cid}/mensagem', {'texto': 'oi'}), (f'/chamado/{cid}/reabrir', {'texto': 'x'}),
                       (f'/chamado/{cid}/confirmar', {'nota': '1'})):
        r = b.cliente.post(url, data={'_csrf': b.token, **dados})
        assert r.status_code == 404, url
    assert 'Segredo da Ana' not in b.cliente.get('/meus-chamados').get_data(as_text=True)
    # o anexo do chamado de A não abre pelo chamado de B
    cid_b = _id(_abrir(b.cliente, b.token, 'Meu problema'))
    assert b.cliente.get(f'/chamado/{cid_b}/anexo/{anexo_id}').status_code == 404
    # anônimo vai para a entrada por código
    r = hd.cliente().get(f'/chamado/{cid}')
    assert r.status_code == 302 and '/entrar' in r.location
    with hd.conexao() as conn:
        assert len(conn.execute('SELECT * FROM mensagens WHERE chamado_id = ?', (cid,)).fetchall()) == 0


def test_chamados_antigos_do_email_aparecem_na_conta(hd):
    hd.c.post('/abrir-chamado', data={'nome': 'Ana', 'email': 'ANA.SOUZA@empresa.exemplo', 'descricao': 'Antigo sem login'})
    a = hd.colaborador(ANA)
    html = a.cliente.get('/meus-chamados').get_data(as_text=True)
    assert 'Antigo sem login' in html
    assert a.cliente.get(f'/chamado/{hd.ultimo_id()}').status_code == 200


def test_quem_deu_mais_um_ve_so_o_resumo(hd):
    a, b = hd.colaborador(ANA, nome='Ana Souza'), hd.colaborador(BIA)
    cid = _id(_abrir(a.cliente, a.token, 'ERP não abre no faturamento', 'sistemas'))
    tok = hd.entrar()
    _ti_responder(hd, tok, cid, 'Ana, qual o seu ramal?')
    r = b.cliente.post(f'/chamado/{cid}/mais-um', data={'_csrf': b.token})
    assert r.status_code == 302 and f'/chamado/{cid}' in r.location
    html = b.cliente.get(f'/chamado/{cid}').get_data(as_text=True)
    assert 'Você deu +1' in html
    assert 'Ana Souza' not in html and ANA not in html and 'qual o seu ramal' not in html  # nada de quem abriu
    assert b.cliente.post(f'/chamado/{cid}/mensagem', data={'_csrf': b.token, 'texto': 'x'}).status_code == 403
    assert 'ERP' in b.cliente.get('/meus-chamados').get_data(as_text=True)
    # +1 de novo não duplica; no próprio chamado não conta
    b.cliente.post(f'/chamado/{cid}/mais-um', data={'_csrf': b.token})
    a.cliente.post(f'/chamado/{cid}/mais-um', data={'_csrf': a.token})
    assert len(hd.chamado(cid)['mais_um']) == 1


# ---------------------------------------------------------------- nota interna

def test_nota_interna_nunca_aparece_para_o_colaborador(hd):
    a = hd.colaborador(ANA)
    cid = _id(_abrir(a.cliente, a.token))
    tok = hd.entrar()
    hd.correio.corpos.clear()
    r = hd.c.post(f'/admin/chamado/{cid}/responder', data={
        '_csrf': tok, 'texto': 'NOTA-SECRETA: trocar fusor, garantia vencida', 'interna': '1',
        'anexos[]': (io.BytesIO(JPEG), 'interno.jpg')}, content_type='multipart/form-data')
    assert r.status_code == 302
    with hd.conexao() as conn:
        anexo_id = conn.execute('SELECT id FROM anexos WHERE chamado_id = ? AND interno = 1', (cid,)).fetchone()[0]
    html = a.cliente.get(f'/chamado/{cid}').get_data(as_text=True)
    assert 'NOTA-SECRETA' not in html and 'interno.jpg' not in html
    assert a.cliente.get(f'/chamado/{cid}/anexo/{anexo_id}').status_code == 404
    assert a.cliente.get(f'/chamado/{cid}/estado').get_json()['mensagens'] == 0
    assert hd.correio.corpos == []  # nota interna não gera e-mail
    assert 'NOTA-SECRETA' in hd.c.get(f'/admin/chamado/{cid}').get_data(as_text=True)  # o TI vê
    assert hd.auditoria('chamado.nota_interna')
    # nota interna não pode "pedir resposta" ao colaborador
    r = hd.c.post(f'/admin/chamado/{cid}/responder', data={'_csrf': tok, 'texto': 'x', 'interna': '1',
                                                          'status_depois': 'Aguardando Colaborador'})
    assert hd.chamado(cid)['status'] == 'Pendente'


def test_tecnico_sem_permissao_de_nota_nao_grava(hd, monkeypatch):
    from helpdesk.seguranca import permissoes as P
    tec = hd.entrar_como('tec', 'tecnico')
    cid = _id(_abrir(hd.colaborador(ANA).cliente, 'tok-' + ANA))
    monkeypatch.setitem(P.MATRIZ, 'tecnico', P.MATRIZ['tecnico'] - {'chamado.nota_interna'})
    r = tec.cliente.post(f'/admin/chamado/{cid}/responder', data={'_csrf': tec.token, 'texto': 'x', 'interna': '1'})
    assert r.status_code == 403


# ---------------------------------------------------------------- fluxo completo

def test_fluxo_abrir_conversar_reabrir_avaliar(hd):
    a = hd.colaborador(ANA, nome='Ana Souza')
    r = _abrir(a.cliente, a.token, 'ERP trava ao emitir CT-e', 'sistemas', **{'anexos[]': (io.BytesIO(MP4), 'tela.mp4')})
    cid = _id(r)
    c = hd.chamado(cid)
    assert c['categoria'] == 'sistemas' and c['email'] == ANA and c['anexos']['videos']
    assert '[EMAIL' not in str(c)
    assert ANA in [d for d, _ in hd.correio.enviados]  # confirmação
    tok = hd.entrar()
    # TI pede informação: "Precisamos de você"
    hd.correio.corpos.clear()
    _ti_responder(hd, tok, cid, 'Qual o número do CT-e?', status_depois='Aguardando Colaborador')
    assert hd.chamado(cid)['status'] == 'Aguardando Colaborador'
    assert [(d, s) for d, s, _ in hd.correio.corpos] == [(ANA, f'Chamado #{cid}: o TI precisa de uma resposta sua')]
    meus = a.cliente.get('/meus-chamados').get_data(as_text=True)
    assert 'Precisamos de você' in meus and 'pt-ponto' in meus  # novidade
    html = a.cliente.get(f'/chamado/{cid}').get_data(as_text=True)
    assert 'Qual o número do CT-e?' in html
    assert 'pt-ponto' not in a.cliente.get('/meus-chamados').get_data(as_text=True)  # viu: some o ponto
    # colaborador responde com print colado: volta para atendimento e o TI é avisado
    hd.correio.corpos.clear()
    r = a.cliente.post(f'/chamado/{cid}/mensagem', data={'_csrf': a.token, 'texto': 'CT-e 4512',
                                                         'anexos[]': (io.BytesIO(JPEG), 'print-1030.png')},
                       content_type='multipart/form-data')
    assert r.status_code == 302
    assert hd.chamado(cid)['status'] == 'Em Andamento'
    assert hd.correio.corpos[0][0] == hd.correio.admin and 'respondeu' in hd.correio.corpos[0][1]
    assert 'respondeu' in hd.c.get('/admin').get_data(as_text=True)  # indicador na fila do TI
    # TI conclui com a resposta (vira a solução)
    _ti_responder(hd, tok, cid, 'Reinstalei o certificado.', status_depois='Concluído')
    c = hd.chamado(cid)
    assert c['status'] == 'Concluído' and c['solucao'] == 'Reinstalei o certificado.'
    assert 'Resolvido — confirme' in a.cliente.get('/meus-chamados').get_data(as_text=True)
    # ainda não resolveu: reabre
    r = a.cliente.post(f'/chamado/{cid}/reabrir', data={'_csrf': a.token, 'texto': 'Voltou a travar'})
    c = hd.chamado(cid)
    assert c['status'] == 'Pendente' and c['reaberturas'] == 1 and c['data_conclusao'] is None
    # TI conclui de novo; colaborador confirma com nota 5
    hd.c.post(f'/status/{cid}', data={'_csrf': tok, 'status': 'Concluído', 'solucao': 'Atualizei o Java'})
    r = a.cliente.post(f'/chamado/{cid}/confirmar', data={'_csrf': a.token, 'nota': '5', 'comentario': 'Valeu!'})
    c = hd.chamado(cid)
    assert c['fechado_em'] and c['avaliacao'] == 5 and c['avaliacao_comentario'] == 'Valeu!'
    assert 'Encerrado' in a.cliente.get(f'/chamado/{cid}').get_data(as_text=True)
    # encerrado: não reabre nem recebe mensagem
    a.cliente.post(f'/chamado/{cid}/reabrir', data={'_csrf': a.token, 'texto': 'x'})
    a.cliente.post(f'/chamado/{cid}/mensagem', data={'_csrf': a.token, 'texto': 'x'})
    assert hd.chamado(cid)['status'] == 'Concluído'
    acoes = {x['acao'] for x in hd.auditoria()}
    assert {'chamado.responder', 'chamado.mensagem', 'chamado.reabrir', 'chamado.avaliar', 'chamado.status'} <= acoes
    tela_ti = hd.c.get(f'/admin/chamado/{cid}').get_data(as_text=True)
    assert 'CT-e 4512' in tela_ti and 'Valeu!' in tela_ti and 'print-1030.png' in tela_ti


def test_resolvido_sem_resposta_fecha_sozinho(hd):
    a = hd.colaborador(ANA)
    cid = _id(_abrir(a.cliente, a.token))
    tok = hd.entrar()
    hd.c.post(f'/status/{cid}', data={'_csrf': tok, 'status': 'Concluído', 'solucao': 'resolvido'})
    with hd.conexao() as conn:
        assert portal.fechar_vencidos(conn, 5) == []  # ainda no prazo
        conn.execute("UPDATE chamados SET data_conclusao = '2020-01-01 00:00:00' WHERE id = ?", (cid,))
    with hd.conexao() as conn:
        assert portal.fechar_vencidos(conn, 5) == [cid]
        assert portal.fechar_vencidos(conn, 5) == []  # idempotente
    c = hd.chamado(cid)
    assert c['fechado_em'] and c['fechado_auto'] == 1
    assert 'Encerrado automaticamente' in a.cliente.get(f'/chamado/{cid}').get_data(as_text=True)
    assert hd.auditoria('chamado.fechar_auto')[0]['usuario'] == 'sistema'


# ---------------------------------------------------------------- anexos

def test_anexos_conferidos_pelo_conteudo_e_limites(hd):
    a = hd.colaborador(ANA)
    r = _abrir(a.cliente, a.token, **{'anexos[]': (io.BytesIO(b'MZ executavel'), 'foto.jpg')})
    assert r.status_code == 400 and 'não é foto nem vídeo' in r.get_data(as_text=True)
    muitos = [(io.BytesIO(JPEG), f'f{i}.jpg') for i in range(6)]
    r = _abrir(a.cliente, a.token, **{'anexos[]': muitos})
    assert r.status_code == 400 and 'no máximo 5' in r.get_data(as_text=True)
    assert hd.ultimo_id() is None
    cid = _id(_abrir(a.cliente, a.token, **{'anexos[]': (io.BytesIO(JPEG), '../../etc/passwd.jpg')}))
    with hd.conexao() as conn:
        anexo = conn.execute('SELECT * FROM anexos WHERE chamado_id = ?', (cid,)).fetchone()
    assert re.fullmatch(r'IMG_[0-9a-f]{32}\.jpg', anexo['arquivo']) and '/' not in anexo['nome_original']
    r = a.cliente.get(f'/chamado/{cid}/anexo/{anexo["id"]}')
    assert r.mimetype == 'image/jpeg' and r.headers['X-Content-Type-Options'] == 'nosniff'


# ---------------------------------------------------------------- limites por conta

def test_limite_de_chamados_por_conta(hd, monkeypatch):
    a = hd.colaborador(ANA)
    monkeypatch.setattr(portal, 'CHAMADOS_HORA_CONTA', 2)
    assert _abrir(a.cliente, a.token).status_code == 302
    hd.resetar_limitador()
    assert _abrir(a.cliente, a.token).status_code == 302
    hd.resetar_limitador()  # o limite por IP não é o que barra aqui
    r = _abrir(a.cliente, a.token)
    assert r.status_code == 429 and 'muitos chamados' in r.get_data(as_text=True)


def test_logado_precisa_do_token_para_abrir(hd):
    a = hd.colaborador(ANA)
    assert _abrir(a.cliente, 'token-errado').status_code == 400


# ---------------------------------------------------------------- preferências

def test_quem_desliga_avisos_nao_recebe_email(hd):
    a = hd.colaborador(ANA)
    a.cliente.post('/preferencias', data={'_csrf': a.token, 'nome': 'Ana Souza', 'setor': 'RH'})  # sem notif_email
    with hd.conexao() as conn:
        assert conn.execute('SELECT notif_email, setor FROM colaboradores WHERE email = ?', (ANA,)).fetchone()[:] == (0, 'RH')
    hd.correio.enviados.clear()
    cid = _id(_abrir(a.cliente, a.token))
    tok = hd.entrar()
    _ti_responder(hd, tok, cid, 'Já vou aí')
    hd.c.post(f'/status/{cid}', data={'_csrf': tok, 'status': 'Concluído'})
    assert ANA not in [d for d, _ in hd.correio.enviados]
    assert hd.correio.admin in [d for d, _ in hd.correio.enviados]  # o TI continua sendo avisada


# ---------------------------------------------------------------- base de conhecimento e avisos

def test_base_de_conhecimento(hd):
    tok = hd.entrar()
    r = hd.c.post('/admin/conhecimento/novo', data={
        '_csrf': tok, 'titulo': 'Impressora com papel atolado', 'passos': 'Desligue\n[foto 1] Abra a tampa\nDica: puxe devagar',
        'categoria': 'impressora', 'palavras': 'enroscou, papel preso', 'imagens[]': (io.BytesIO(JPEG), 'tampa.jpg')},
        content_type='multipart/form-data')
    assert r.status_code == 302
    a = hd.colaborador(ANA)
    slug = 'impressora-com-papel-atolado'
    assert a.cliente.get(f'/ajuda/{slug}').status_code == 404  # rascunho
    assert hd.c.get(f'/ajuda/{slug}').status_code == 200  # o TI pré-visualiza
    artigo_id = int(re.search(r'/admin/conhecimento/(\d+)', r.location).group(1))
    hd.c.post(f'/admin/conhecimento/{artigo_id}', data={'_csrf': tok, 'titulo': 'Impressora com papel atolado',
                                                       'passos': 'Desligue\n[foto 1] Abra a tampa', 'publicado': '1',
                                                       'palavras': 'enroscou, papel preso'})
    html = a.cliente.get(f'/ajuda/{slug}').get_data(as_text=True)
    assert 'Abra a tampa' in html and '/ajuda/imagem/' in html
    # busca sem acento e por sinônimo; sugestão enquanto digita
    assert slug in a.cliente.get('/ajuda?q=ENROSCOU').get_data(as_text=True)
    sug = a.cliente.get('/ajuda/sugestoes?q=papel+atolado+na+bandeja&categoria=impressora').get_json()
    assert sug['artigos'][0]['titulo'] == 'Impressora com papel atolado'
    # isso ajudou? um voto por pessoa
    for _ in range(2):
        a.cliente.post(f'/ajuda/{slug}/voto', data={'_csrf': a.token, 'ajudou': '1'})
    with hd.conexao() as conn:
        assert conn.execute('SELECT ajudou FROM artigos WHERE slug = ?', (slug,)).fetchone()[0] == 1
    assert any(x['acao'] == 'artigo.criar' for x in hd.auditoria())


def test_parecidos_e_mais_um_pelo_abrir_chamado(hd):
    a, b = hd.colaborador(ANA), hd.colaborador(BIA)  # mesmo setor (Faturamento)
    cid = _id(_abrir(a.cliente, a.token, 'Internet caiu', 'internet'))
    sug = b.cliente.get('/ajuda/sugestoes?q=sem+internet&categoria=internet').get_json()
    assert [p['id'] for p in sug['parecidos']] == [cid] and sug['parecidos'][0]['acao']
    assert ANA not in str(sug)
    assert a.cliente.get('/ajuda/sugestoes?q=x&categoria=internet').get_json()['parecidos'] == []  # o próprio não


def test_aviso_atualiza_todos_os_chamados_ligados(hd):
    tok = hd.entrar()
    hd.c.post('/admin/avisos', data={'_csrf': tok, 'titulo': 'ERP fora do ar desde 9h', 'nivel': 'critico'})
    a, b = hd.colaborador(ANA), hd.colaborador(BIA)
    assert 'ERP fora do ar desde 9h' in a.cliente.get('/').get_data(as_text=True)
    ids = [_id(_abrir(x.cliente, x.token, 'ERP não abre', 'sistemas')) for x in (a, b)]
    for cid in ids:
        hd.c.post(f'/admin/chamado/{cid}/aviso', data={'_csrf': tok, 'aviso_id': '1'})
    hd.correio.enviados.clear()
    hd.c.post('/admin/avisos/1', data={'_csrf': tok, 'texto': 'Servidor reiniciado, voltando aos poucos'})
    assert sorted(d for d, _ in hd.correio.enviados) == [ANA, BIA]
    for x, cid in zip((a, b), ids, strict=True):
        assert 'voltando aos poucos' in x.cliente.get(f'/chamado/{cid}').get_data(as_text=True)
    hd.c.post('/admin/avisos/1', data={'_csrf': tok, 'texto': '', 'encerrar': '1'})
    assert 'ERP fora do ar' not in a.cliente.get('/').get_data(as_text=True)


def test_mais_um_so_no_que_apareceria_como_parecido(hd):
    a = hd.colaborador(ANA)
    c = hd.colaborador('caio.r@empresa.exemplo', setor='Operação')  # outro setor
    cid = _id(_abrir(a.cliente, a.token, 'Senha do banco expirou', 'acesso'))
    r = c.cliente.post(f'/chamado/{cid}/mais-um', data={'_csrf': c.token})
    assert r.status_code == 302 and '/abrir-chamado' in r.location
    assert hd.chamado(cid)['mais_um'] == []
    assert c.cliente.get(f'/chamado/{cid}').status_code == 404


def test_colaborador_em_rota_da_ti_vai_para_o_login(hd):
    a = hd.colaborador(ANA)
    r = a.cliente.get('/admin/chamado/1')
    assert r.status_code == 302 and '/login' in r.location
