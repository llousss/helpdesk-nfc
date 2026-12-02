"""Ações remotas (fase 06): servidor (catálogo, permissões, política, validações de IP, fila, auditoria) e o agente de
verdade falando com ele pelo test_client, com um executor FALSO (nada roda na máquina de quem testa)."""
import io
import json
import time
import zipfile

import pytest
from agente_ti import acoes as acoes_agente
from agente_ti import cliente
from test_agente import INV, SERVIDOR, montar

from helpdesk.db.repositorios import acoes as repo
from helpdesk.db.repositorios import agente as repo_agente
from helpdesk.seguranca import assinatura as ass
from helpdesk.servicos import acoes, agente
from helpdesk.servicos.auditoria import PAINEL

MAC = 'AA:BB:CC:DD:EE:01'
INV_FIXO = {**INV, 'rede': [{**INV['rede'][0], 'dhcp': False}]}


class ExecutorFalso:
    """Faz de conta que é o Windows: registra o que pediram e devolve respostas combinadas."""

    def __init__(self):
        self.chamadas = []
        self.respostas_mensagem = []
        self.conflito = None
        self.rede = {'nome': 'Ethernet', 'dhcp': True, 'ip': '198.51.100.50', 'prefixo': 24, 'gateway': '198.51.100.1',
                     'dns': ['198.51.100.1'], 'dns_estatico': False}
        self.pacote = None

    def _ok(self, nome, *args):
        self.chamadas.append((nome, *args))
        return f'{nome} ok'

    def spooler(self, limpar):
        return self._ok('spooler', limpar)

    def adaptadores_dhcp(self):
        return ['Wi-Fi'] if self.rede.get('dhcp') else []

    def dhcp_renovar(self):
        return self._ok('dhcp_renovar')

    def dns_limpar(self):
        return self._ok('dns_limpar')

    def gpupdate(self):
        return self._ok('gpupdate')

    def mensagem(self, texto, segundos=0, perguntar=False):
        self.chamadas.append(('mensagem', texto, segundos, perguntar))
        return self.respostas_mensagem.pop(0) if self.respostas_mensagem else 'ok'

    def reiniciar(self, segundos=60):
        return self._ok('reiniciar', segundos)

    def diagnostico(self, log_agente=None):
        self.chamadas.append(('diagnostico',))
        if self.pacote is not None:
            return self.pacote
        memoria = io.BytesIO()
        with zipfile.ZipFile(memoria, 'w') as zf:
            zf.writestr('rede.txt', 'ipconfig /all de mentira')
        return memoria.getvalue()

    def rede_ler(self, mac):
        self.chamadas.append(('rede_ler', mac))
        return dict(self.rede)

    def rede_conflito(self, ip, mac):
        self.chamadas.append(('rede_conflito', ip))
        return self.conflito

    def rede_aplicar(self, mac, cfg):
        self.chamadas.append(('rede_aplicar', mac, dict(cfg)))
        if cfg.get('dhcp'):
            self.rede = {**self.rede, 'dhcp': True}
        else:
            self.rede = {**self.rede, 'dhcp': False, 'ip': cfg['ip'], 'prefixo': cfg['prefixo'],
                         'gateway': cfg['gateway'], 'dns': cfg['dns']}
        return 'ok'

    def desinstalar_preparar(self, pasta):
        return self._ok('desinstalar_preparar', pasta)

    def desinstalar_iniciar(self):
        return self._ok('desinstalar')


class Relogio:
    """Relógio de mentira: `dormir` avança o tempo (a troca de IP espera sem esperar de verdade)."""

    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t

    def dormir(self, s):
        self.t += s


def _montar(pasta, monkeypatch, modo):
    ctx = montar(pasta, monkeypatch, modo)
    with ctx.conexao() as conn:
        ctx.privada_servidor = agente.chave_servidor(conn, ctx.config)[0]

    def origem(ip, bloqueado=False):
        """Transporte que "sai" pelo IP pedido: o servidor vê REMOTE_ADDR = ip (ou a rede cai, se bloqueado)."""
        def transporte(metodo, url, corpo, cab, destino=None):
            if bloqueado or ctx.bloquear_servidor:
                raise cliente.ErroRede('servidor bloqueado no teste')
            cab = {k: v for k, v in cab.items() if k not in ('Content-Length', 'Content-Type')}
            r = ctx.cliente().open(url[len(SERVIDOR):], method=metodo, data=corpo, headers=cab,
                                   content_type='application/json', environ_base={'REMOTE_ADDR': ctx.ip_saida or ip})
            return r.status_code, dict(r.headers), r.get_data()
        return transporte
    ctx.origem, ctx.bloquear_servidor, ctx.ip_saida = origem, False, None

    def maquina(nome='m1', inv=None, executor=None, **kw):
        relogio = kw.pop('relogio', None) or Relogio()
        a = ctx.novo_agente(nome, inv=inv, executor=executor or ExecutorFalso(), transporte_origem=origem,
                            relogio=relogio, dormir=relogio.dormir, **kw)
        a.relogio_falso = relogio
        a.proximo_inventario = 0
        a.passo()  # registro + inventário
        return a
    ctx.maquina = maquina

    def politica(ligar=True, **campos):
        form = {f'acao_{k}': '1' for k in acoes.CATALOGO}
        form.update({'sub_redes': '198.51.100.0/24', 'reservados': '198.51.100.1 198.51.100.10',
                     'dhcp_inicio': '198.51.100.100', 'dhcp_fim': '198.51.100.200', 'prazo_rede_s': '90'})
        form.update(campos)
        with ctx.conexao() as conn:
            acoes.salvar_politica(conn, PAINEL, form)
            acoes.chave_geral(conn, PAINEL, ligar)
    ctx.politica = politica

    def pedir(login, perfil, did, tipo, reautenticado=True, **form):
        u = ctx.entrar_como(login, perfil, reautenticado=reautenticado) if login not in ctx.logados else \
            ctx.logados[login]
        ctx.logados[login] = u
        return u.cliente.post(f'/admin/dispositivos/{did}/acoes',
                              data={'_csrf': u.token, 'tipo': tipo, 'motivo': 'teste automático', **form})
    ctx.logados = {}
    ctx.pedir = pedir
    return ctx


@pytest.fixture
def sim(pasta, monkeypatch):
    return _montar(pasta, monkeypatch, 'simulacao')


@pytest.fixture
def real(pasta, monkeypatch):
    return _montar(pasta, monkeypatch, 'real')


def novo_chamado(ctx, cod=None):
    from helpdesk.db.repositorios import chamados as repo_chamados
    with ctx.conexao() as conn:
        return repo_chamados.inserir(conn, 'Ana', 'ana@empresa.exemplo', 'Não imprime', equipamento_codigo=cod)


def acao(ctx, acao_id):
    with ctx.conexao() as conn:
        return repo.obter(conn, acao_id)


def ultima(ctx):
    with ctx.conexao() as conn:
        return repo.obter(conn, conn.execute('SELECT MAX(id) FROM acoes_remotas').fetchone()[0])


def entregar(a):
    """Uma volta do agente: vida (fica sabendo da fila) -> GET /comandos -> roda o que veio."""
    a.proxima_vida = 0
    a.passo()
    a.processar_fila()


def comando(ctx, did, acao_nome='dns_limpar', parametros=None, **mudar):
    c = {'v': 1, 'id': mudar.pop('id', None) or __import__('secrets').token_hex(16), 'dispositivo': did,
         'acao': acao_nome, 'parametros': parametros or {}, 'simulacao': False, 'emitido': int(time.time()),
         'expira': int(time.time()) + 600}
    c.update(mudar)
    return acoes.assinar_comando(ctx.privada_servidor, c)


# ---------------------------------------------------------------- protocolo e catálogo

def test_texto_do_comando_igual_no_servidor_e_no_agente():
    from agente_ti import protocolo
    c = {'v': 1, 'id': 'a' * 32, 'parametros': {'texto': 'Olá "TI"\n<b>'}, 'simulacao': True}
    assert ass.texto_comando(c) == protocolo.texto_comando(c)


def test_catalogo_igual_no_servidor_e_no_agente():
    assert tuple(acoes.ORDEM) == acoes_agente.CATALOGO


def test_agente_recusa_parametro_fora_do_combinado():
    with pytest.raises(acoes_agente.Recusado):
        acoes_agente.validar('mensagem', {'texto': 'oi', 'comando': 'calc.exe'})
    with pytest.raises(acoes_agente.Recusado):
        acoes_agente.validar('powershell', {'script': 'Remove-Item C:\\'})
    with pytest.raises(acoes_agente.Recusado):
        acoes_agente.validar('dns_limpar', {'extra': 1})
    with pytest.raises(acoes_agente.Recusado):
        acoes_agente.validar('rede_ip', {'mac': MAC, 'adaptador': 'x', 'modo': 'fixo', 'prazo_s': 90,
                                         'ip': "1.2.3.4'; calc", 'prefixo': 24, 'gateway': '1.2.3.1', 'dns': ['1.1.1.1']})
    with pytest.raises(acoes_agente.Recusado):  # IP público
        acoes_agente.validar('rede_ip', {'mac': MAC, 'adaptador': 'x', 'modo': 'fixo', 'prazo_s': 90,
                                         'ip': '8.8.8.10', 'prefixo': 24, 'gateway': '8.8.8.1', 'dns': ['8.8.8.8']})
    assert acoes_agente.validar('reiniciar', {'aviso_min': 5, 'adiamentos': 2, 'adiar_min': 60})['aviso_min'] == 5
    with pytest.raises(acoes_agente.Recusado):
        acoes_agente.validar('reiniciar', {'aviso_min': True, 'adiamentos': 2, 'adiar_min': 60})


# ---------------------------------------------------------------- ponta a ponta

def test_simulacao_ponta_a_ponta_com_auditoria_e_nota_no_chamado(sim):
    sim.politica()
    a = sim.maquina()
    tok = sim.entrar()
    cod = sim.cadastrar(tok, tipo='computador', nome='PC Faturamento')
    cid = novo_chamado(sim, cod)
    r = sim.pedir('tec', 'tecnico', a.estado['id'], 'spooler', limpar_fila='1', chamado=str(cid))
    assert r.status_code == 302 and '/admin/acoes/' in r.location
    x = ultima(sim)
    assert x['situacao'] == 'aguardando' and x['simulacao'] == 1 and x['chamado_id'] == cid
    entregar(a)
    x = acao(sim, x['id'])
    assert x['situacao'] == 'concluida' and x['resultado'].startswith('Simulação')
    assert a.executor.chamadas == []  # simulação: nada rodou
    acoes_audit = [x['acao'] for x in sim.auditoria() if x['alvo_tipo'] == 'acao_remota']
    assert acoes_audit == ['acao.pedir', 'acao.entregar', 'acao.executando', 'acao.resultado']
    with sim.conexao() as conn:
        msgs = conn.execute('SELECT tipo, texto FROM mensagens WHERE chamado_id = ?', (cid,)).fetchall()
    assert any(m['tipo'] == 'nota' and 'SIMULAÇÃO' in m['texto'] for m in msgs)
    assert not any(m['tipo'] == 'evento' and 'impressão' in m['texto'] for m in msgs)  # simulação não avisa


def test_real_executa_e_colaborador_ve_em_linguagem_simples(real):
    real.politica()
    a = real.maquina()
    tok = real.entrar()
    cod = real.cadastrar(tok, tipo='computador', nome='PC Faturamento')
    cid = novo_chamado(real, cod)
    real.pedir('tec', 'tecnico', a.estado['id'], 'spooler', limpar_fila='1', chamado=str(cid))
    entregar(a)
    assert ('spooler', True) in a.executor.chamadas
    assert ultima(real)['situacao'] == 'concluida'
    with real.conexao() as conn:
        eventos = [m['texto'] for m in conn.execute("SELECT texto FROM mensagens WHERE chamado_id = ? AND tipo = 'evento'",
                                                     (cid,))]
    assert 'O TI reiniciou o serviço de impressão do seu computador.' in eventos


def test_cada_acao_de_baixo_risco_chama_so_o_seu_executor(real):
    real.politica()
    a = real.maquina()
    for tipo, chamada in (('dhcp_renovar', 'dhcp_renovar'), ('dns_limpar', 'dns_limpar'), ('gpupdate', 'gpupdate')):
        a.executor.chamadas.clear()
        real.pedir('tec', 'tecnico', a.estado['id'], tipo)
        entregar(a)
        assert [c[0] for c in a.executor.chamadas] == [chamada]
        assert ultima(real)['situacao'] == 'concluida'
    real.pedir('tec', 'tecnico', a.estado['id'], 'inventario')
    entregar(a)
    assert ultima(real)['situacao'] == 'concluida' and a.proximo_inventario == 0
    real.pedir('tec', 'tecnico', a.estado['id'], 'mensagem', texto='Vou reiniciar às 12h.\nSalve tudo.')
    entregar(a)
    assert a.executor.chamadas[-1][:2] == ('mensagem', 'Vou reiniciar às 12h.\nSalve tudo.')
    a.executor.respostas_mensagem = ['sem_usuario']
    real.pedir('tec', 'tecnico', a.estado['id'], 'mensagem', texto='Oi')
    entregar(a)
    assert ultima(real)['situacao'] == 'falhou' and 'Ninguém' in ultima(real)['resultado']


def test_diagnostico_volta_como_pacote_so_para_a_ti(real):
    real.politica()
    a = real.maquina()
    real.pedir('tec', 'tecnico', a.estado['id'], 'diagnostico')
    entregar(a)
    x = ultima(real)
    assert x['situacao'] == 'concluida' and x['dados']['arquivo'] == f'diagnostico-{x["comando_id"]}.zip'
    tec = real.logados['tec']
    r = tec.cliente.get(f'/admin/acoes/{x["id"]}/diagnostico')
    assert r.status_code == 200 and r.mimetype == 'application/zip'
    assert zipfile.ZipFile(io.BytesIO(r.data)).namelist() == ['rede.txt']
    colab = real.entrar_como('ana', 'colaborador')
    assert colab.cliente.get(f'/admin/acoes/{x["id"]}/diagnostico').status_code == 302  # vai para o login do TI
    a.executor.pacote = b'isto nao e zip'
    real.pedir('tec', 'tecnico', a.estado['id'], 'diagnostico')
    entregar(a)
    assert ultima(real)['situacao'] == 'falhou' and 'recusado' in ultima(real)['resultado']


def test_reiniciar_com_adiamento_pelo_usuario(real):
    real.politica()
    a = real.maquina()
    a.esperar = lambda s: False  # não espera de verdade o adiamento
    a.executor.respostas_mensagem = ['nao', 'sim']
    r = real.pedir('chefe', 'admin', a.estado['id'], 'reiniciar', aviso_min='5', adiamentos='2', adiar_min='60')
    assert r.status_code == 302
    entregar(a)
    msgs = [c for c in a.executor.chamadas if c[0] == 'mensagem']
    assert len(msgs) == 2 and msgs[0][3] is True and msgs[0][2] == 300
    assert ('reiniciar', 60) in a.executor.chamadas
    assert ultima(real)['situacao'] == 'concluida'
    assert any(x['acao'] == 'acao.adiada' for x in real.auditoria())


def test_reinicio_agendado_so_sai_na_hora(real):
    real.politica()
    a = real.maquina()
    r = real.pedir('chefe', 'admin', a.estado['id'], 'reiniciar', agendar_para='2099-01-01T12:00')
    assert r.status_code == 302 and '/conta/confirmar' not in r.location
    flash = real.logados['chefe'].cliente.get(r.location).get_data(as_text=True)
    assert 'no máximo 7 dias' in flash
    from datetime import datetime, timedelta
    quando = (datetime.now() + timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M')
    real.pedir('chefe', 'admin', a.estado['id'], 'reiniciar', agendar_para=quando)
    x = ultima(real)
    assert x['agendada_para'] and x['situacao'] == 'aguardando'
    entregar(a)
    assert acao(real, x['id'])['situacao'] == 'aguardando'  # ainda não é a hora
    assert not [c for c in a.executor.chamadas if c[0] == 'reiniciar']


def test_desinstalar_revoga_o_dispositivo(real):
    real.politica()
    a = real.maquina()
    real.pedir('chefe', 'admin', a.estado['id'], 'desinstalar')
    entregar(a)
    assert ultima(real)['situacao'] == 'concluida'
    assert a.executor.chamadas[-1][0] == 'desinstalar'
    with real.conexao() as conn:
        assert repo_agente.dispositivo(conn, a.estado['id'])['revogado_em']


# ---------------------------------------------------------------- permissões, reautenticação, HTTPS, política

def test_matriz_de_permissao_por_acao(sim):
    sim.politica()
    a = sim.maquina()
    did = a.estado['id']
    for tipo in ('inventario', 'spooler', 'dhcp_renovar', 'dns_limpar', 'gpupdate', 'mensagem', 'diagnostico'):
        r = sim.pedir('tec', 'tecnico', did, tipo, texto='oi')
        assert r.status_code == 302 and '/admin/acoes/' in r.location, tipo
    for tipo in ('reiniciar', 'rede_ip', 'desinstalar'):
        assert sim.pedir('tec', 'tecnico', did, tipo).status_code == 403, tipo
        assert sim.logados['tec'].cliente.get(f'/admin/dispositivos/{did}/acoes/nova?tipo={tipo}').status_code == 403
    gestor = sim.entrar_como('g', 'gestor')
    assert gestor.cliente.post(f'/admin/dispositivos/{did}/acoes', data={'_csrf': gestor.token, 'tipo': 'dns_limpar',
                                                                         'motivo': 'teste'}).status_code == 403
    colab = sim.entrar_como('ana', 'colaborador')
    r = colab.cliente.post(f'/admin/dispositivos/{did}/acoes', data={'_csrf': colab.token, 'tipo': 'dns_limpar'})
    assert r.status_code == 302 and '/login' in r.location
    html_tec = sim.logados['tec'].cliente.get(f'/admin/dispositivos/{did}/acoes/nova').get_data(as_text=True)
    assert 'Reiniciar o serviço de impressão' in html_tec and 'Desinstalar o agente' not in html_tec


def test_alto_risco_pede_reautenticacao_e_guarda_o_rascunho(sim):
    sim.politica()
    a = sim.maquina(inv=INV_FIXO)
    did = a.estado['id']
    r = sim.pedir('chefe', 'admin', did, 'rede_ip', reautenticado=False, mac=MAC, modo='dhcp', motivo='voltar DHCP')
    assert r.status_code == 302 and '/conta/confirmar' in r.location and 'rascunho' in r.location
    assert ultima(sim) is None
    adm = sim.logados['chefe']
    assert adm.cliente.get(f'/admin/dispositivos/{did}/acoes/nova?tipo=rede_ip').status_code == 302  # pede antes
    sim.sessao_ti(adm.cliente, 'chefe', reautenticado=True)
    html = adm.cliente.get(f'/admin/dispositivos/{did}/acoes/nova?tipo=rede_ip&rascunho=1').get_data(as_text=True)
    assert 'value="voltar DHCP"' in html  # o que foi digitado voltou
    r = adm.cliente.post(f'/admin/dispositivos/{did}/acoes', data={'_csrf': adm.token, 'tipo': 'rede_ip', 'etapa': 'revisar',
                                                                   'mac': MAC, 'modo': 'dhcp', 'motivo': 'voltar DHCP'})
    assert r.status_code == 200 and '198.51.100.50 → DHCP' in r.get_data(as_text=True) and ultima(sim) is None
    r = adm.cliente.post(f'/admin/dispositivos/{did}/acoes', data={'_csrf': adm.token, 'tipo': 'rede_ip',
                                                                   'mac': MAC, 'modo': 'dhcp', 'motivo': 'voltar DHCP'})
    assert r.status_code == 302 and ultima(sim)['reautenticado'] == 1


def test_https_obrigatorio_quando_ligado(pasta, monkeypatch):
    monkeypatch.setenv('ACOES_EXIGEM_HTTPS', '1')
    ctx = _montar(pasta, monkeypatch, 'simulacao')
    ctx.politica()
    a = ctx.maquina()
    u = ctx.entrar_como('tec', 'tecnico')
    dados = {'_csrf': u.token, 'tipo': 'dns_limpar', 'motivo': 'teste https'}
    r = u.cliente.post(f'/admin/dispositivos/{a.estado["id"]}/acoes', data=dados)
    assert ultima(ctx) is None and 'https' in u.cliente.get(r.location).get_data(as_text=True)
    r = u.cliente.post(f'/admin/dispositivos/{a.estado["id"]}/acoes', data=dados, base_url='https://localhost')
    assert r.status_code == 302 and ultima(ctx) is not None


def test_politica_desliga_acao_e_motivo_obrigatorio(sim):
    sim.politica(acao_mensagem='0')
    a = sim.maquina()
    r = sim.pedir('tec', 'tecnico', a.estado['id'], 'mensagem', texto='oi')
    assert ultima(sim) is None
    assert 'desligada na política' in sim.logados['tec'].cliente.get(r.location, follow_redirects=True).get_data(
        as_text=True)
    sim.pedir('tec', 'tecnico', a.estado['id'], 'dns_limpar', motivo='abc')
    assert ultima(sim) is None
    with sim.conexao() as conn, pytest.raises(acoes.Erro, match='Sub-rede'):
        acoes.salvar_politica(conn, PAINEL, {'sub_redes': '8.8.8.0/24'})


def test_politica_pede_reautenticacao_e_desligar_e_imediato(sim):
    sim.politica()
    a = sim.maquina()
    sim.pedir('tec', 'tecnico', a.estado['id'], 'dns_limpar')
    adm = sim.entrar_como('chefe', 'admin')
    r = adm.cliente.post('/admin/acoes/politica', data={'_csrf': adm.token, 'sub_redes': '203.0.113.0/24'})
    assert '/conta/confirmar' in r.location
    r = adm.cliente.post('/admin/acoes/ligar', data={'_csrf': adm.token})
    assert '/conta/confirmar' in r.location
    r = adm.cliente.post('/admin/acoes/desligar', data={'_csrf': adm.token})  # emergência: sem reautenticação
    assert r.status_code == 302
    assert ultima(sim)['situacao'] == 'cancelada'
    assert adm.cliente.get('/admin/acoes/politica').status_code == 200
    tec = sim.logados['tec']
    assert tec.cliente.post('/admin/acoes/desligar', data={'_csrf': tec.token}).status_code == 403


# ---------------------------------------------------------------- chave geral, assinatura, replay, validade

def test_chave_geral_desligada_agente_recusa_ate_comando_assinado(sim):
    sim.politica()
    a = sim.maquina()
    a.proxima_vida = 0
    a.passo()
    assert a.acoes_ligadas
    with sim.conexao() as conn:
        acoes.chave_geral(conn, PAINEL, False)
    a.proxima_vida = 0
    a.passo()
    assert not a.acoes_ligadas
    assert a.receber_comando(comando(sim, a.estado['id'])) is None
    r = sim.pedir('tec', 'tecnico', a.estado['id'], 'dns_limpar')
    assert ultima(sim) is None and 'chave geral' in sim.logados['tec'].cliente.get(r.location).get_data(as_text=True)


def test_agente_recusa_adulterado_repetido_vencido_e_de_outra_maquina(sim):
    sim.politica()
    a = sim.maquina()
    a.acoes_ligadas = True
    did = a.estado['id']
    adulterado = comando(sim, did)
    adulterado['comando']['acao'] = 'desinstalar'
    assert a.receber_comando(adulterado) is None
    assert a.receber_comando(comando(sim, 'f' * 32)) is None                      # outra máquina
    agora = int(time.time())
    assert a.receber_comando(comando(sim, did, emitido=agora - 3600, expira=agora - 3000)) is None  # vencido
    assert a.receber_comando(comando(sim, did, expira=agora + 86400)) is None    # validade longa demais
    assert a.receber_comando(comando(sim, did, acao_nome='powershell', parametros={'script': 'x'})) is None
    outra_chave = ass.nova_privada()
    falso = acoes.assinar_comando(outra_chave, comando(sim, did)['comando'])
    assert a.receber_comando(falso) is None                                      # assinado por outra chave
    bom = comando(sim, did)
    assert a.receber_comando(bom) is not None
    assert a.receber_comando(bom) is None                                        # repetido
    a.reportar = lambda cid, dados: True  # comandos montados no teste não existem na fila do servidor
    a.processar_fila()
    assert [c[0] for c in a.executor.chamadas] == ['dns_limpar']                 # só o bom rodou


def test_agente_com_acoes_desligadas_no_agente_json(sim, pasta):
    sim.politica()
    a = sim.maquina()
    a.acoes_local = False  # = "acoes": false no agente.json
    a.acoes_ligadas = True
    assert a.receber_comando(comando(sim, a.estado['id'])) is None


def test_estado_de_comando_de_outra_maquina_e_404(sim):
    sim.politica()
    a = sim.maquina('m1')
    b = sim.maquina('m2', codigo=sim.codigo())
    sim.pedir('tec', 'tecnico', a.estado['id'], 'dns_limpar')
    x = ultima(sim)
    with pytest.raises(cliente.Recusado) as e:
        b.cliente.pedir('POST', f'/api/agente/v1/comandos/{x["comando_id"]}/estado', {'situacao': 'concluida'})
    assert e.value.status == 404
    assert acao(sim, x['id'])['situacao'] == 'aguardando'


def test_cancelar_so_antes_da_entrega_e_expirar(sim):
    sim.politica()
    a = sim.maquina()
    sim.pedir('tec', 'tecnico', a.estado['id'], 'dns_limpar')
    x = ultima(sim)
    tec = sim.logados['tec']
    tec.cliente.post(f'/admin/acoes/{x["id"]}/cancelar', data={'_csrf': tec.token})
    assert acao(sim, x['id'])['situacao'] == 'cancelada'
    entregar(a)
    assert a.executor.chamadas == []
    sim.pedir('tec', 'tecnico', a.estado['id'], 'gpupdate')
    y = ultima(sim)
    a.proxima_vida = 0
    a.passo()  # entregue (não processa a fila)
    tec.cliente.post(f'/admin/acoes/{y["id"]}/cancelar', data={'_csrf': tec.token})
    assert acao(sim, y['id'])['situacao'] == 'entregue'
    from datetime import UTC, datetime, timedelta
    with sim.conexao() as conn:
        acoes.expirar(conn, datetime.now(UTC) + timedelta(minutes=20))
    assert acao(sim, y['id'])['situacao'] == 'expirada'
    a.processar_fila()  # o servidor recusa o "executando" de ação expirada: a máquina não roda mais
    assert acao(sim, y['id'])['situacao'] == 'expirada' and a.executor.chamadas == []
    sim.pedir('tec', 'tecnico', a.estado['id'], 'dns_limpar')
    z = ultima(sim)
    with sim.conexao() as conn:
        acoes.expirar(conn, datetime.now(UTC) + timedelta(days=2))
    assert acao(sim, z['id'])['situacao'] == 'expirada' and 'online' in acao(sim, z['id'])['resultado']


# ---------------------------------------------------------------- troca de IP

def _form_ip(**mudar):
    f = {'mac': MAC, 'modo': 'fixo', 'ip': '198.51.100.70', 'mascara': '255.255.255.0', 'gateway': '198.51.100.1',
         'dns1': '198.51.100.1'}
    f.update(mudar)
    return f


@pytest.mark.parametrize('mudar, erro', [
    ({'ip': '203.0.113.5', 'gateway': '203.0.113.1'}, 'fora das sub-redes'),
    ({'ip': '198.51.100.10'}, 'reservados'),
    ({'ip': '198.51.100.150'}, 'faixa do DHCP'),
    ({'ip': '198.51.100.255'}, 'broadcast'),
    ({'gateway': '203.0.113.1'}, 'gateway'),
    ({'ip': '198.51.100.1'}, 'gateway'),
    ({'ip': '198.51.100.999'}, 'IPv4 válido'),
    ({'dns1': ''}, 'DNS'),
    ({'mascara': '255.0.255.0'}, 'Máscara'),
    ({'mac': 'AA:AA:AA:AA:AA:AA'}, 'adaptador'),
    ({'modo': 'qualquer'}, 'modo'),
])
def test_validacoes_de_ip(sim, mudar, erro):
    sim.politica()
    a = sim.maquina()
    with sim.conexao() as conn:
        disp = repo_agente.dispositivo(conn, a.estado['id'])
        with pytest.raises(acoes.Erro, match=erro):
            acoes.validar_rede(conn, disp, _form_ip(**mudar), acoes.politica(conn))


def test_ip_em_conflito_com_equipamento_ou_outra_maquina(sim):
    sim.politica()
    a = sim.maquina()
    tok = sim.entrar()
    sim.cadastrar(tok, nome='Impressora Brother', ip='198.51.100.61')
    sim.maquina('m2', codigo=sim.codigo(), inv={**INV, 'rede': [{**INV['rede'][0], 'ips': ['198.51.100.62']}]})
    with sim.conexao() as conn:
        disp = repo_agente.dispositivo(conn, a.estado['id'])
        with pytest.raises(acoes.Erro, match='Impressora Brother'):
            acoes.validar_rede(conn, disp, _form_ip(ip='198.51.100.61'), acoes.politica(conn))
        with pytest.raises(acoes.Erro, match='máquina'):
            acoes.validar_rede(conn, disp, _form_ip(ip='198.51.100.62'), acoes.politica(conn))
        with pytest.raises(acoes.Erro, match='Nenhuma sub-rede'):
            acoes.validar_rede(conn, disp, _form_ip(), {**acoes.politica(conn), 'sub_redes': []})


def test_troca_de_ip_confirmada_pelo_ip_novo(real):
    real.politica()
    tok = real.entrar()
    cod = real.cadastrar(tok, tipo='computador', nome='PC Faturamento', ip='198.51.100.50')
    a = real.maquina()
    with real.conexao() as conn:
        agente.vincular(conn, PAINEL, a.estado['id'], cod)
    r = real.pedir('chefe', 'admin', a.estado['id'], 'rede_ip', **_form_ip())
    assert r.status_code == 302
    x = ultima(real)
    assert x['resumo'].endswith('198.51.100.50 → 198.51.100.70/24 (fixo), gateway 198.51.100.1, DNS 198.51.100.1')
    entregar(a)
    x = acao(real, x['id'])
    assert x['situacao'] == 'concluida' and '198.51.100.70' in x['resultado']
    aplicadas = [c for c in a.executor.chamadas if c[0] == 'rede_aplicar']
    assert len(aplicadas) == 1 and aplicadas[0][2]['ip'] == '198.51.100.70'   # aplicou e não voltou
    assert ('rede_conflito', '198.51.100.70') in a.executor.chamadas
    assert real.equipamento(cod)['ip'] == '198.51.100.70'
    with real.conexao() as conn:
        textos = [m['texto'] for m in repo_agente.mudancas(conn, a.estado['id'], 10)]
    assert any('IP alterado pelo TI' in t for t in textos)
    import os
    assert not os.path.exists(os.path.join(a.pastas.dados, 'rede_pendente.json'))


def test_troca_de_ip_volta_sozinha_se_o_servidor_nao_responde(real):
    real.politica()
    a = real.maquina()
    real.pedir('chefe', 'admin', a.estado['id'], 'rede_ip', **_form_ip())
    x = ultima(real)
    real.bloquear_servidor = True  # o IP novo "não funciona": nada chega no servidor saindo por ele
    entregar(a)
    aplicadas = [c[2] for c in a.executor.chamadas if c[0] == 'rede_aplicar']
    assert len(aplicadas) == 2 and aplicadas[0]['ip'] == '198.51.100.70' and aplicadas[1]['dhcp'] is True
    x = acao(real, x['id'])
    assert x['situacao'] == 'revertida' and 'sem contato' in x['resultado'] and 'DHCP' in x['resultado']


def test_troca_de_ip_vinda_do_ip_errado_nao_conclui(real):
    real.politica()
    a = real.maquina()
    real.pedir('chefe', 'admin', a.estado['id'], 'rede_ip', **_form_ip())
    real.ip_saida = '198.51.100.50'  # o pedido chega pelo IP antigo (o novo não está valendo)
    entregar(a)
    assert ultima(real)['situacao'] == 'revertida'


def test_conflito_detectado_na_maquina_nao_aplica(real):
    real.politica()
    a = real.maquina()
    a.executor.conflito = '198.51.100.70 já está em uso pelo equipamento de MAC 11-22-33-44-55-66.'
    real.pedir('chefe', 'admin', a.estado['id'], 'rede_ip', **_form_ip())
    entregar(a)
    assert not [c for c in a.executor.chamadas if c[0] == 'rede_aplicar']
    assert ultima(real)['situacao'] == 'falhou' and 'MAC' in ultima(real)['resultado']


def test_agente_que_caiu_no_meio_da_troca_volta_ao_subir(real):
    real.politica()
    a = real.maquina()
    real.pedir('chefe', 'admin', a.estado['id'], 'rede_ip', **_form_ip())
    x = ultima(real)
    a.proxima_vida = 0
    a.passo()
    c = a.fila.get_nowait()  # pegou o comando...
    a.reportar(c['id'], {'situacao': 'executando'})
    import os

    from agente_ti.config import gravar_json
    gravar_json(os.path.join(a.pastas.dados, 'rede_pendente.json'),  # ...aplicou e "caiu" antes de confirmar
                {'id': c['id'], 'mac': MAC, 'anterior': {'dhcp': True, 'dns': [], 'dns_estatico': False}})
    a.recuperar()
    assert a.executor.chamadas[-1] == ('rede_aplicar', MAC, {'dhcp': True, 'dns': [], 'dns_estatico': False})
    assert acao(real, x['id'])['situacao'] == 'revertida'
    assert not os.path.exists(os.path.join(a.pastas.dados, 'rede_pendente.json'))


def test_rede_uma_maquina_por_vez(sim):
    sim.politica()
    a = sim.maquina('m1')
    b = sim.maquina('m2', codigo=sim.codigo())
    sim.pedir('chefe', 'admin', a.estado['id'], 'rede_ip', **_form_ip())
    r = sim.pedir('chefe', 'admin', b.estado['id'], 'rede_ip', **_form_ip(ip='198.51.100.71'))
    assert 'Uma máquina por vez' in sim.logados['chefe'].cliente.get(r.location).get_data(as_text=True)
    with sim.conexao() as conn:
        assert conn.execute("SELECT COUNT(*) FROM acoes_remotas WHERE acao = 'rede_ip'").fetchone()[0] == 1


def test_concluir_rede_sem_ser_pelo_ip_novo_e_recusado(real):
    real.politica()
    a = real.maquina()
    real.pedir('chefe', 'admin', a.estado['id'], 'rede_ip', **_form_ip())
    x = ultima(real)
    a.proxima_vida = 0
    a.passo()
    a.reportar(x['comando_id'], {'situacao': 'executando'})
    with pytest.raises(cliente.Recusado) as e:
        a.cliente.pedir('POST', f'/api/agente/v1/comandos/{x["comando_id"]}/estado', {'situacao': 'concluida'})
    assert e.value.status == 409


# ---------------------------------------------------------------- telas

def test_telas_da_ti(sim):
    sim.politica()
    a = sim.maquina(inv=INV_FIXO)
    did = a.estado['id']
    adm = sim.logados['chefe'] = sim.entrar_como('chefe', 'admin', reautenticado=True)
    for tipo in [None, *acoes.ORDEM]:
        r = adm.cliente.get(f'/admin/dispositivos/{did}/acoes/nova' + (f'?tipo={tipo}' if tipo else ''))
        assert r.status_code == 200, tipo
    html = adm.cliente.get(f'/admin/dispositivos/{did}/acoes/nova?tipo=rede_ip').get_data(as_text=True)
    assert MAC in html and 'reserva no DHCP' in html.replace('Reserva', 'reserva')
    sim.pedir('chefe', 'admin', did, 'dns_limpar')
    x = ultima(sim)
    assert adm.cliente.get('/admin/acoes').status_code == 200
    assert 'Aguardando a máquina' in adm.cliente.get(f'/admin/acoes/{x["id"]}').get_data(as_text=True)
    ev = adm.cliente.get(f'/admin/acoes/{x["id"]}/eventos').get_data(as_text=True)
    assert 'event: acao' in ev and '"situacao": "aguardando"' in ev
    assert 'Ações remotas' in adm.cliente.get(f'/admin/dispositivos/{did}').get_data(as_text=True)
    assert 'Chave geral: LIGADA' in adm.cliente.get('/admin/acoes/politica').get_data(as_text=True)
    assert json.loads(json.dumps(acoes.preparar(x)['situacao_txt'])) == 'Aguardando a máquina'


# ---------------------------------------------------------------- correções do code-review

def test_reinicio_sem_adiamento_cumpre_o_aviso(real):
    real.politica()
    a = real.maquina()
    esperas = []
    a.esperar = lambda s: esperas.append(s) or False
    real.pedir('chefe', 'admin', a.estado['id'], 'reiniciar', aviso_min='5', adiamentos='0')
    entregar(a)
    assert esperas == [300] and ('reiniciar', 60) in a.executor.chamadas


def test_reinicio_com_servico_parando_nao_reinicia_e_avisa(real):
    real.politica()
    a = real.maquina()
    a.esperar = lambda s: True
    real.pedir('chefe', 'admin', a.estado['id'], 'reiniciar', aviso_min='5', adiamentos='0')
    entregar(a)
    assert not [c for c in a.executor.chamadas if c[0] == 'reiniciar']
    assert ultima(real)['situacao'] == 'falhou'


def test_desinstalar_que_falha_ao_preparar_nao_revoga(real):
    real.politica()
    a = real.maquina()

    def falha(pasta):
        raise RuntimeError('schtasks recusou')
    a.executor.desinstalar_preparar = falha
    real.pedir('chefe', 'admin', a.estado['id'], 'desinstalar')
    entregar(a)
    assert ultima(real)['situacao'] == 'falhou'
    with real.conexao() as conn:
        assert not repo_agente.dispositivo(conn, a.estado['id'])['revogado_em']


def test_troca_de_ip_sem_saber_voltar_nao_aplica(real):
    real.politica()
    a = real.maquina()
    a.executor.rede = {**a.executor.rede, 'dhcp': False, 'ip': None, 'prefixo': None}
    real.pedir('chefe', 'admin', a.estado['id'], 'rede_ip', **_form_ip())
    entregar(a)
    assert not [c for c in a.executor.chamadas if c[0] == 'rede_aplicar']
    assert ultima(real)['situacao'] == 'falhou' and 'incompleta' in ultima(real)['resultado']


# ---------------------------------------------------------------- correções da revisão adversarial

def test_comando_que_venceu_na_fila_do_agente_nao_roda(real):
    real.politica()
    a = real.maquina()
    real.pedir('tec', 'tecnico', a.estado['id'], 'dns_limpar')
    a.proxima_vida = 0
    a.passo()                      # recebido e na fila...
    a.fila.queue[0]['expira'] -= 3600  # ...mas o trabalhador ficou ocupado até ele vencer
    a.processar_fila()
    assert a.executor.chamadas == [] and ultima(real)['situacao'] == 'recusada'


def test_chave_geral_desligada_durante_o_adiamento_cancela_o_reinicio(real):
    real.politica()
    a = real.maquina()
    a.executor.respostas_mensagem = ['nao']

    def esperar(s):
        a.acoes_ligadas = False    # admin apertou "Desligar tudo" enquanto esperava
        return False
    a.esperar = esperar
    real.pedir('chefe', 'admin', a.estado['id'], 'reiniciar', adiamentos='1')
    entregar(a)
    assert not [c for c in a.executor.chamadas if c[0] == 'reiniciar']
    assert ultima(real)['situacao'] == 'recusada'


def test_acao_desligada_na_politica_depois_do_pedido_nao_e_entregue(sim):
    sim.politica()
    a = sim.maquina()
    sim.pedir('tec', 'tecnico', a.estado['id'], 'gpupdate')
    sim.politica(acao_gpupdate='0')
    entregar(a)
    assert ultima(sim)['situacao'] == 'cancelada' and a.executor.chamadas == []


def test_agente_recusa_dns_publico():
    with pytest.raises(acoes_agente.Recusado, match='DNS'):
        acoes_agente.validar('rede_ip', {'mac': MAC, 'adaptador': 'x', 'modo': 'fixo', 'prazo_s': 90,
                                         'ip': '198.51.100.70', 'prefixo': 24, 'gateway': '198.51.100.1',
                                         'dns': ['8.8.8.8']})


def test_confirmacao_de_ip_repetida_continua_confirmada(real):
    real.politica()
    a = real.maquina()
    real.pedir('chefe', 'admin', a.estado['id'], 'rede_ip', **_form_ip())
    entregar(a)
    x = ultima(real)
    assert x['situacao'] == 'concluida'
    assert a.confirmar_rede(x['comando_id'], '198.51.100.70') is True  # resposta perdida: reenvio não reverte


def test_pacote_de_diagnostico_com_nome_estranho_e_recusado(real):
    real.politica()
    a = real.maquina()
    memoria = io.BytesIO()
    with zipfile.ZipFile(memoria, 'w') as zf:
        zf.writestr('../../atalho.lnk', 'x')
    a.executor.pacote = memoria.getvalue()
    real.pedir('tec', 'tecnico', a.estado['id'], 'diagnostico')
    entregar(a)
    assert ultima(real)['situacao'] == 'falhou' and 'inesperados' in ultima(real)['resultado']


# ---------------------------------------------------------------- windows.py (regressão do teste no notebook, 11/11)

def test_powershell_com_progresso_no_stderr_nao_quebra_o_json(monkeypatch):
    """Com -EncodedCommand o PowerShell manda o progresso ("Preparando módulos...") em CLIXML no stderr: o JSON do
    stdout tem de ser lido sozinho (a 1ª troca de IP real falhou em "Não consegui ler a configuração de rede")."""
    import subprocess
    from types import SimpleNamespace

    from agente_ti import windows
    json_ok = b'{"dhcp":true,"prefixo":24,"gateway":"198.51.100.1","ip":"198.51.100.66","dns_estatico":false,"dns":[]}'
    clixml = b'#< CLIXML\r\n<Objs Version="1.1.0.1"><Obj S="progress" RefId="0"></Obj></Objs>'
    scripts = []

    def falso(args, **kw):
        scripts.append(args)
        return SimpleNamespace(returncode=0, stdout=json_ok, stderr=clixml)
    monkeypatch.setattr(subprocess, 'run', falso)
    assert windows.Windows().rede_ler(MAC)['ip'] == '198.51.100.66'
    import base64
    script = base64.b64decode(scripts[0][-1]).decode('utf-16-le')
    assert script.startswith("$ProgressPreference = 'SilentlyContinue'")

    erro = (b'#< CLIXML\r\n<Objs><S S="Error">Adaptador n\xc3\xa3o encontrado_x000D__x000A_</S></Objs>')
    monkeypatch.setattr(subprocess, 'run', lambda args, **kw: SimpleNamespace(returncode=1, stdout=b'', stderr=erro))
    with pytest.raises(windows.ErroExecucao, match='Adaptador'):
        windows.Windows().rede_ler(MAC)


def test_scripts_do_conflito_sem_chave_dobrada():
    """`}}` fora de f-string virava erro de sintaxe no PowerShell (achado na conferência real, 11/11)."""
    import inspect

    from agente_ti import windows
    fonte = inspect.getsource(windows.Windows.rede_conflito)
    assert "'00-00-00-00-00-00' }}" not in fonte


# ---------------------------------------------------------------- inventário depois da troca (teste no notebook, 11/11)

def test_troca_confirmada_atualiza_a_rede_do_inventario_e_o_formulario(real):
    real.politica()
    a = real.maquina()
    real.pedir('chefe', 'admin', a.estado['id'], 'rede_ip', **_form_ip())
    entregar(a)
    with real.conexao() as conn:
        disp = repo_agente.dispositivo(conn, a.estado['id'])
        ad = acoes.adaptadores(disp)[0]
        assert (ad['ip'], ad['dhcp'], ad['prefixo'], ad['gateway']) == ('198.51.100.70', False, 24, '198.51.100.1')
        assert 'fe80::1' in json.loads(disp['inventario'])['rede'][0]['ips']  # IPv6 continua
    # o próximo pedido já parte do IP novo: voltar para DHCP é aceito (antes dizia "já está em DHCP")
    r = real.pedir('chefe', 'admin', a.estado['id'], 'rede_ip', mac=MAC, modo='dhcp')
    assert r.status_code == 302 and ultima(real)['resumo'].endswith('198.51.100.70 → DHCP (automático)')


def test_adaptador_virtual_fica_fora_da_lista(sim):
    sim.politica()
    loopback = {'nome': 'Topaz Loopback', 'descricao': 'Topaz Loopback', 'mac': '02:00:4C:4F:4F:50',
                'ips': ['54.232.189.113'], 'mascaras': ['255.255.255.255'], 'dhcp': False, 'tipo': 'cabo'}
    a = sim.maquina(inv={**INV, 'rede': [INV['rede'][0], loopback]})
    with sim.conexao() as conn:
        macs = [x['mac'] for x in acoes.adaptadores(repo_agente.dispositivo(conn, a.estado['id']))]
    assert macs == [MAC]


def test_renovar_dhcp_sem_adaptador_em_dhcp_diz_a_verdade(real):
    """Teste real (11/11): com o Wi-Fi em IP fixo, a ação dizia "IP renovado" sem renovar nada."""
    real.politica()
    a = real.maquina()
    a.executor.rede = {**a.executor.rede, 'dhcp': False}
    real.pedir('tec', 'tecnico', a.estado['id'], 'dhcp_renovar')
    entregar(a)
    assert ultima(real)['situacao'] == 'falhou' and 'Nada a renovar' in ultima(real)['resultado']
    assert not [c for c in a.executor.chamadas if c[0] == 'dhcp_renovar']
    a.executor.rede = {**a.executor.rede, 'dhcp': True}
    real.pedir('tec', 'tecnico', a.estado['id'], 'dhcp_renovar')
    entregar(a)
    assert ultima(real)['situacao'] == 'concluida' and 'Wi-Fi' in ultima(real)['resultado']
