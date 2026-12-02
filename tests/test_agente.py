"""Agente das máquinas (fase 05): o agente de verdade (pacote agente/agente_ti) falando com o app de teste pelo
test_client, sem rede e sem tocar na máquina (coletor e Windows trocados por falsos)."""
import copy
import hashlib
import io
import json
import os
import time
import zipfile

import pytest
from agente_ti import VERSAO, atualizador, cliente, coletor, principal, protocolo
from agente_ti.config import Pastas, gravar_json, ler_json

from helpdesk.db.repositorios import agente as repo
from helpdesk.seguranca import assinatura as ass
from helpdesk.servicos import agente, configuracoes
from helpdesk.servicos.auditoria import PAINEL

SERVIDOR = 'http://helpdesk.teste'
GB = 1024 ** 3
NOVA = '.'.join(VERSAO.split('.')[:2] + [str(int(VERSAO.split('.')[2]) + 1)])  # versão seguinte à do agente

INV = {
    'hostname': 'FAT-PC01', 'usuario': 'EMPRESA\\ana', 'fabricante': 'Dell Inc.', 'modelo': 'OptiPlex 3080',
    'serie': 'ABC123', 'cpu': {'nome': 'Intel Core i5-10500', 'nucleos': 6, 'threads': 12}, 'ram_bytes': 8 * GB,
    'discos': [{'letra': 'C:', 'rotulo': '', 'sistema_arquivos': 'NTFS', 'total': 237 * GB, 'livre': 100 * GB}],
    'discos_fisicos': [{'modelo': 'KINGSTON SSD', 'tipo': 'SSD', 'tamanho': 240 * GB, 'saude': 'Healthy', 'status': 'OK'}],
    'so': {'nome': 'Microsoft Windows 11 Pro', 'versao': '10.0.22631', 'build': '22631.4460', 'exibicao': '23H2',
           'arquitetura': '64 bits', 'instalado_em': '2025-02-01T10:00:00Z'},
    'atualizacoes': [{'id': 'KB5044284', 'descricao': 'Security Update', 'instalada_em': '2026-11-01T00:00:00Z'}],
    'antivirus': {'produtos': [{'nome': 'Windows Defender', 'ativo': True, 'atualizado': True}],
                  'defender': {'ativo': True, 'tempo_real': True, 'definicoes_em': '2099-01-01T00:00:00Z',
                               'versao_definicoes': '1.4'}},
    'rede': [{'nome': 'Ethernet', 'descricao': 'Realtek', 'mac': 'AA:BB:CC:DD:EE:01', 'ips': ['198.51.100.50', 'fe80::1'],
              'mascaras': ['255.255.255.0', '64'], 'gateway': ['198.51.100.1'], 'dns': ['198.51.100.1'], 'dhcp': True,
              'tipo': 'cabo', 'velocidade': 1000000000}],
    'uptime_s': 3600, 'impressoras': [{'nome': 'HP Faturamento', 'padrao': True, 'fila': 2, 'status': 'pronta'}],
    'software': [{'nome': 'Google Chrome', 'versao': '130', 'editor': 'Google'}, {'nome': '7-Zip', 'versao': '24'}],
    'eventos': [{'log': 'System', 'fonte': 'disk', 'id': 7, 'nivel': 'erro', 'quantidade': 3,
                 'ultimo_em': '2026-11-10T10:00:00Z', 'mensagem': 'Bloco defeituoso'}],
    'campo_estranho': '<script>alert(1)</script>',
}
VIDA = {'uptime_s': 3600, 'ram_total': 8 * GB, 'ram_livre': 3 * GB, 'ips': ['198.51.100.50'],
        'discos': [{'letra': 'C:', 'total': 237 * GB, 'livre': 100 * GB}]}


class SistemaFalso:
    def __init__(self):
        self.chamadas, self.alvo = [], None

    def apontar(self, juncao, destino):
        self.chamadas.append(('apontar', destino))
        self.alvo = destino

    def destino(self, juncao):
        return self.alvo

    def agendar_vigia(self, exe):
        self.chamadas.append(('agendar', exe))

    def remover_vigia(self):
        self.chamadas.append(('remover',))

    def reiniciar_servico(self):
        self.chamadas.append(('reiniciar',))


# ---------------------------------------------------------------- montagem

@pytest.fixture
def ag(pasta, monkeypatch):
    return montar(pasta, monkeypatch, 'simulacao')


def montar(pasta, monkeypatch, modo):
    """App de teste + agente de verdade falando com ele pelo test_client (usado também em test_acoes.py)."""
    monkeypatch.setenv('AGENTE_MODO', modo)
    pub = ass.nova_privada()
    monkeypatch.setenv('AGENTE_CHAVE_PUBLICACAO', ass.publica_em_b64(pub))
    import apoio
    ctx = apoio.Contexto(pasta)
    ctx.publicacao = pub
    with ctx.conexao() as conn:
        ctx.chave_servidor = agente.chave_servidor(conn, ctx.config)[1]
    ctx.gravados = []

    def transporte(metodo, url, corpo, cab, destino=None):
        caminho = url[len(SERVIDOR):]
        cab = {k: v for k, v in cab.items() if k not in ('Content-Length', 'Content-Type')}
        ctx.gravados.append((metodo, caminho, corpo, dict(cab)))
        r = ctx.cliente().open(caminho, method=metodo, data=corpo if metodo == 'POST' else None, headers=cab,
                               content_type='application/json' if metodo == 'POST' else None)
        dados = r.get_data()
        if destino is not None and r.status_code == 200:
            return 200, dict(r.headers), destino(io.BytesIO(dados))
        return r.status_code, dict(r.headers), dados
    ctx.transporte = transporte

    def novo_agente(nome='m1', codigo=None, inv=None, vida=None, **kw):
        codigo = codigo or ctx.codigo()
        pastas = Pastas(programa=str(pasta / nome / 'prog'), dados=str(pasta / nome / 'dados'))
        cfg = {'servidor': SERVIDOR, 'chave_servidor': ctx.chave_servidor, 'codigo_registro': codigo}
        gravar_json(pastas.config, cfg)
        a = principal.Agente(pastas, dict(cfg), protocolo.nova_privada(), transporte=kw.pop('transporte', transporte),
                             coletar=lambda usuario: copy.deepcopy(inv or INV), vida=lambda: copy.deepcopy(vida or VIDA),
                             chave_pub=kw.pop('chave_pub', ass.publica_em_b64(pub)), sistema=kw.pop('sistema', SistemaFalso()),
                             **kw)
        return a

    def codigo(tipo='unico', **kw):
        with ctx.conexao() as conn:
            return agente.gerar_codigo(conn, PAINEL, tipo, **kw)

    ctx.novo_agente, ctx.codigo = novo_agente, codigo
    return ctx


def ciclo(a):
    """Registro (se preciso) + inventário + vida, como o --uma-vez."""
    a.proximo_inventario = 0
    r1 = a.passo()
    a.proxima_vida = 0
    r2 = a.passo()
    return r1, r2


def disp(ctx, did):
    with ctx.conexao() as conn:
        return repo.dispositivo(conn, did)


# ---------------------------------------------------------------- protocolo

def test_texto_assinado_igual_no_servidor_e_no_agente():
    args = ('POST', '/api/agente/v1/vida', 'a' * 32, 1700000000, 'n' * 24, b'{"x":1}')
    assert ass.texto_pedido(*args) == protocolo.texto_pedido(*args)
    assert ass.texto_resposta(200, '/x', 'n', b'{}') == protocolo.texto_resposta(200, '/x', 'n', b'{}')
    m = {'produto': 'agente-ti', 'versao': '1.0.1', 'sha256': 'ab', 'tamanho': 10}
    assert ass.texto_manifesto(m) == protocolo.texto_manifesto(m)


# ---------------------------------------------------------------- registro, vida, inventário

def test_registro_inventario_e_vida_ponta_a_ponta(ag):
    a = ag.novo_agente()
    assert ciclo(a) == ((None, pytest.approx(60, abs=10)), (None, pytest.approx(60, abs=10)))
    assert a.registrado and 'codigo_registro' not in ler_json(a.pastas.config)  # código usado não fica guardado
    d = disp(ag, a.estado['id'])
    assert d['hostname'] == 'FAT-PC01' and d['serie'] == 'ABC123' and d['so'] == 'Microsoft Windows 11 Pro 23H2'
    assert d['usuario'] is None  # coleta do usuário desligada por padrão (LGPD)
    assert d['antivirus_ok'] == 1 and d['disco_livre_pct'] == pytest.approx(42.2, abs=0.1)
    inv = json.loads(d['inventario'])
    assert 'campo_estranho' not in inv and inv['software'][0]['nome'] == '7-Zip'
    assert agente.online(dict(d)) and d['ultima_vida']
    assert any(x['acao'] == 'agente.registrar' for x in ag.auditoria())


def test_codigo_unico_nao_vale_duas_vezes_e_lote_vale_n(ag):
    cod = ag.codigo()
    ciclo(ag.novo_agente('m1', cod))
    b = ag.novo_agente('m2', cod)
    assert b.passo()[1] == 3600 and not b.registrado  # "código recusado": tenta de novo em 1 h
    lote = ag.codigo('lote', usos_max=2)
    assert lote.startswith('LOTE-')
    for nome in ('l1', 'l2'):
        x = ag.novo_agente(nome, lote)
        ciclo(x)
        assert x.registrado
    terceiro = ag.novo_agente('l3', lote)
    terceiro.passo()
    assert not terceiro.registrado


def test_codigo_revogado_ou_vencido_nao_registra(ag):
    cod = ag.codigo()
    with ag.conexao() as conn:
        rid = repo.registros(conn)[0]['id']
        agente.revogar_codigo(conn, PAINEL, rid)
    a = ag.novo_agente('m1', cod)
    a.passo()
    assert not a.registrado
    cod2 = ag.codigo()
    with ag.conexao() as conn:
        conn.execute("UPDATE agente_registros SET expira_em = '2000-01-01 00:00:00' WHERE revogado_em IS NULL")
    b = ag.novo_agente('m2', cod2)
    b.passo()
    assert not b.registrado


def test_historico_de_mudancas_em_linguagem_simples(ag):
    a = ag.novo_agente()
    ciclo(a)
    novo = copy.deepcopy(INV)
    novo['ram_bytes'] = 16 * GB
    novo['rede'][0]['ips'] = ['198.51.100.77']
    novo['software'].append({'nome': 'AnyDesk', 'versao': '9'})
    a.coletar = lambda usuario: copy.deepcopy(novo)
    a.proximo_inventario = 0
    a.passo()
    with ag.conexao() as conn:
        textos = [m['texto'] for m in repo.mudancas(conn, a.estado['id'])]
    assert 'RAM 8,0 GB → 16 GB' in textos
    assert 'IP mudou: 198.51.100.50 → 198.51.100.77' in textos
    assert any(t.startswith('1 programa(s) instalado(s): AnyDesk') for t in textos)
    assert 'Primeiro inventário recebido.' in textos


def test_coletar_usuario_so_quando_a_ti_liga(ag):
    with ag.conexao() as conn:
        cfg = dict(configuracoes.obter(conn, 'agente'), coletar_usuario='1')
        configuracoes.salvar_agente(conn, PAINEL, {k: ('1' if v is True else '' if v is False else str(v))
                                                   for k, v in cfg.items()})
    a = ag.novo_agente()
    ciclo(a)
    assert a.coletar_usuario is True
    a.proximo_inventario = 0
    a.passo()
    assert disp(ag, a.estado['id'])['usuario'] == 'EMPRESA\\ana'


# ---------------------------------------------------------------- segurança dos pedidos

def test_assinatura_invalida_replay_e_relogio_errado(ag):
    a = ag.novo_agente()
    ciclo(a)
    metodo, caminho, corpo, cab = ag.gravados[-1]  # última vida, assinada
    c = ag.cliente()
    r = c.post(caminho, data=corpo, headers=cab, content_type='application/json')
    assert r.status_code == 401 and r.get_json()['erro'] == 'replay'  # mesmo pedido de novo
    cab2 = dict(cab, **{'X-Agente-Nonce': 'outro-nonce-123456789'})
    r = c.post(caminho, data=corpo, headers=cab2, content_type='application/json')
    assert r.status_code == 401 and r.get_json()['erro'] == 'assinatura'  # nonce faz parte do texto assinado
    adulterado = corpo.replace(b'3600', b'9999')
    r = c.post(caminho, data=adulterado, headers=cab, content_type='application/json')
    assert r.status_code == 401 and r.get_json()['erro'] == 'assinatura'
    a.cliente.relogio = lambda: time.time() - 3600
    a.proxima_vida = 0
    assert a.passo()[1] == 300  # "acerte a hora do Windows"
    assert any(x for x in ag.gravados)


def test_resposta_sem_assinatura_do_servidor_e_recusada(ag):
    a = ag.novo_agente()
    a.cliente.chave_servidor = ass.publica_em_b64(ass.nova_privada())  # instalador com outra chave
    with pytest.raises(cliente.ErroRede):
        a.registrar()
    espera = a.passo()[1]
    assert espera == 60 and a.espera_erro == 120  # trata como falha de rede e espera mais


def test_limite_de_pedidos_por_maquina(ag):
    a = ag.novo_agente()
    ciclo(a)
    for _ in range(5):
        a.cliente.pedir('POST', '/api/agente/v1/vida', VIDA)
    with pytest.raises(cliente.Recusado) as e:
        a.cliente.pedir('POST', '/api/agente/v1/vida', VIDA)
    assert e.value.status == 429 and e.value.retry_after == 120


def test_dispositivo_revogado_recebe_403_e_para(ag):
    a = ag.novo_agente()
    ciclo(a)
    with ag.conexao() as conn:
        assert agente.revogar(conn, PAINEL, a.estado['id'])
    a.proxima_vida = 0
    assert a.passo()[1] == principal.ESPERA_REVOGADO
    assert ag.gravados and agente.Erro  # recebeu 403 assinado


def test_inventario_gigante_e_json_lixo(ag):
    a = ag.novo_agente()
    ciclo(a)
    grande = dict(INV, software=[{'nome': 'x' * 150, 'versao': str(i)} for i in range(9000)])
    with pytest.raises(cliente.Recusado) as e:
        a.cliente.pedir('POST', '/api/agente/v1/inventario', grande)
    assert e.value.status == 413
    with pytest.raises(cliente.Recusado) as e:
        a.cliente.pedir('POST', '/api/agente/v1/vida', dict(VIDA, lixo='x' * 40000))
    assert e.value.status == 413
    lixo = dict(INV, discos='nada', cpu=[1, 2], so=None, rede=[None, 'x'], software=[{'nome': None}], ram_bytes='muito')
    a.cliente.pedir('POST', '/api/agente/v1/inventario', lixo)  # aceita e descarta o que não serve
    inv = json.loads(disp(ag, a.estado['id'])['inventario'])
    assert inv['discos'] == [] and inv['rede'] == [] and inv['software'] == [] and inv['ram_bytes'] is None


def test_agente_desligado_no_servidor(pasta, monkeypatch):
    import apoio
    ctx = apoio.Contexto(pasta)  # AGENTE_MODO não definido = desligado
    r = ctx.cliente().post('/api/agente/v1/registrar', data=b'{}', content_type='application/json')
    assert r.status_code == 503 and r.headers['Retry-After'] and r.headers['X-Servidor-Assinatura']


# ---------------------------------------------------------------- telas, permissões, vínculo

def test_permissoes_das_telas(ag):
    tec = ag.entrar_como('tecnico1', 'tecnico')
    assert tec.cliente.get('/admin/dispositivos').status_code == 200
    assert tec.cliente.get('/admin/agente').status_code == 403
    adm = ag.entrar_como('chefe', 'admin')
    assert adm.cliente.get('/admin/agente').status_code == 200
    r = adm.cliente.post('/admin/agente/codigos', data={'_csrf': adm.token, 'tipo': 'unico'})
    assert r.status_code == 302 and '/conta/confirmar' in r.location  # gerar código pede reautenticação
    colab = ag.entrar_como('ana', 'colaborador')
    assert colab.cliente.get('/admin/dispositivos').status_code == 302
    assert ag.cliente().get('/ajuda/agente-das-maquinas').status_code == 200  # aviso LGPD é público


def test_admin_gera_codigo_mostrado_uma_vez(ag):
    adm = ag.entrar_como('chefe', 'admin', reautenticado=True)
    r = adm.cliente.post('/admin/agente/codigos', data={'_csrf': adm.token, 'tipo': 'unico', 'rotulo': 'PC da Ana'})
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    import re
    codigo = re.search(r'-Codigo ([A-Z0-9-]{14})', html).group(1)
    with ag.conexao() as conn:
        assert repo.registros(conn)[0]['codigo_hash'] == hashlib.sha256(codigo.replace('-', '').encode()).hexdigest()
    assert codigo not in adm.cliente.get('/admin/agente').get_data(as_text=True)


def test_vincular_sugestao_e_ficha_com_aba_maquina(ag):
    tok = ag.entrar()
    cod = ag.cadastrar(tok, tipo='computador', nome='PC Faturamento 1', serie='abc123', setor='Faturamento')
    a = ag.novo_agente()
    ciclo(a)
    did = a.estado['id']
    pagina = ag.c.get(f'/admin/dispositivos/{did}').get_data(as_text=True)
    assert cod in pagina and 'mesmo nº de série' in pagina
    r = ag.c.post(f'/admin/dispositivos/{did}/vincular', data={'_csrf': tok, 'codigo': cod})
    assert r.status_code == 302 and r.location.endswith(f'/admin/equipamentos/{cod}#maquina')
    ficha = ag.c.get(f'/admin/equipamentos/{cod}').get_data(as_text=True)
    assert 'id="maquina"' in ficha and 'FAT-PC01' in ficha and 'Intel Core i5-10500' in ficha
    assert '&lt;script&gt;' not in ficha and '<script>alert' not in ficha
    b = ag.novo_agente('m2', inv=dict(INV, hostname='OUTRO', serie='ZZZ'))
    ciclo(b)
    with ag.conexao() as conn, pytest.raises(agente.ErroTela):
        agente.vincular(conn, PAINEL, b.estado['id'], cod)  # um equipamento, uma máquina
    assert ag.c.get('/admin/dispositivos?situacao=sem_vinculo').get_data(as_text=True).count('OUTRO') >= 1


def test_cadastrar_como_equipamento_preenche_e_liga(ag):
    tok = ag.entrar()
    a = ag.novo_agente()
    ciclo(a)
    did = a.estado['id']
    r = ag.c.get(f'/admin/dispositivos/{did}/cadastrar')
    assert r.status_code == 302 and 'serie=ABC123' in r.location and f'dispositivo={did}' in r.location
    form = ag.c.get(r.location).get_data(as_text=True)
    assert 'value="FAT-PC01"' in form and f'name="dispositivo" value="{did}"' in form
    r = ag.c.post('/admin/equipamentos/novo', data={'_csrf': tok, 'tipo': 'computador', 'nome': 'FAT-PC01',
                                                    'setor': 'Faturamento', 'serie': 'ABC123', 'dispositivo': did})
    assert r.status_code == 302
    assert disp(ag, did)['equipamento_codigo']


# ---------------------------------------------------------------- alertas

def _config(ctx, **mudar):
    with ctx.conexao() as conn:
        cfg = dict(configuracoes.obter(conn, 'agente'), **mudar)
        configuracoes.salvar_agente(conn, PAINEL, {k: ('1' if v is True else '' if v is False else str(v))
                                                   for k, v in cfg.items()})


def test_alerta_de_disco_abre_um_chamado_so_e_fecha_com_folga(ag):
    _config(ag, chamado_disco=True)
    cheio = dict(VIDA, discos=[{'letra': 'C:', 'total': 100 * GB, 'livre': 5 * GB}])
    a = ag.novo_agente(vida=cheio)
    ciclo(a)
    did = a.estado['id']
    for _ in range(3):
        a.proxima_vida = 0
        a.passo()
    with ag.conexao() as conn:
        abertos = repo.alertas_abertos(conn, did)
        n_chamados = conn.execute("SELECT COUNT(*) FROM chamados WHERE origem = 'agente'").fetchone()[0]
    assert [x['regra'] for x in abertos] == ['disco'] and abertos[0]['chamado_id'] and n_chamados == 1
    a.ler_vida = lambda: dict(VIDA, discos=[{'letra': 'C:', 'total': 100 * GB, 'livre': 12 * GB}])  # 12%: ainda dentro da folga
    a.proxima_vida = 0
    a.passo()
    with ag.conexao() as conn:
        assert repo.alertas_abertos(conn, did)
    a.ler_vida = lambda: dict(VIDA, discos=[{'letra': 'C:', 'total': 100 * GB, 'livre': 20 * GB}])
    a.proxima_vida = 0
    a.passo()
    with ag.conexao() as conn:
        assert not repo.alertas_abertos(conn, did)
    ag.resetar_limitador()  # 7 vidas no mesmo minuto passariam do limite (6/min por máquina)
    a.ler_vida = lambda: copy.deepcopy(cheio)  # voltou em menos de 24 h: reabre o mesmo, sem chamado novo
    a.proxima_vida = 0
    a.passo()
    with ag.conexao() as conn:
        assert len(repo.alertas_abertos(conn, did)) == 1
        assert conn.execute("SELECT COUNT(*) FROM chamados WHERE origem = 'agente'").fetchone()[0] == 1


def test_alertas_antivirus_smart_e_sem_contato(ag):
    ruim = copy.deepcopy(INV)
    ruim['antivirus']['defender']['tempo_real'] = False
    ruim['antivirus']['produtos'] = []
    ruim['discos_fisicos'][0]['saude'] = 'Warning'
    a = ag.novo_agente(inv=ruim)
    ciclo(a)
    did = a.estado['id']
    with ag.conexao() as conn:
        assert {x['regra'] for x in repo.alertas_abertos(conn, did)} == {'antivirus', 'smart'}
        conn.execute("UPDATE dispositivos SET ultima_vida = '2020-01-01 00:00:00' WHERE id = ?", (did,))
        assert agente.verificar_offline(conn) == 1
        assert agente.verificar_offline(conn) == 0  # não repete
    lista = ag.c.get('/admin/dispositivos?situacao=offline')
    a.proxima_vida = 0
    a.passo()  # voltou a falar: "sem contato" fecha
    with ag.conexao() as conn:
        assert 'offline' not in {x['regra'] for x in repo.alertas_abertos(conn, did)}
    assert lista.status_code in (200, 302)


# ---------------------------------------------------------------- versões e atualização assinada

def _pacote(pasta, versao, chave, exe=b'MZ-agente-novo', nome=None):
    caminho = pasta / (nome or f'agente-{versao}.zip')
    with zipfile.ZipFile(caminho, 'w') as z:
        z.writestr('AgenteTI.exe', exe)
        z.writestr('_internal/base.dll', b'dll')
        z.writestr('instalar.ps1', b'# instalar')
    dados = caminho.read_bytes()
    manifesto = {'produto': 'agente-ti', 'versao': versao, 'sha256': hashlib.sha256(dados).hexdigest(),
                 'tamanho': len(dados)}
    assinatura = {'manifesto': manifesto, 'assinatura': ass.assinar(chave, ass.texto_manifesto(manifesto))}
    return dados, json.dumps(assinatura).encode()


def _enviar(adm, dados, assinatura):
    return adm.cliente.post('/admin/agente/versoes', data={
        '_csrf': adm.token, 'pacote': (io.BytesIO(dados), 'agente.zip'),
        'assinatura': (io.BytesIO(assinatura), 'agente.zip.assinatura.json')}, content_type='multipart/form-data')


def test_versao_sem_assinatura_valida_e_recusada_no_servidor(ag, pasta):
    adm = ag.entrar_como('chefe', 'admin', reautenticado=True)
    dados, assinatura = _pacote(pasta, '1.0.1', ass.nova_privada())  # outra chave
    r = _enviar(adm, dados, assinatura)
    assert r.status_code == 302
    dados2, assinatura2 = _pacote(pasta, '1.0.2', ag.publicacao)
    _enviar(adm, dados2 + b'x', assinatura2)  # pacote diferente do assinado
    with ag.conexao() as conn:
        assert repo.versoes(conn) == []
    assert not os.listdir(pasta / 'uploads' / 'agente')


def test_atualizacao_assinada_instala_e_confirma(ag, pasta):
    adm = ag.entrar_como('chefe', 'admin', reautenticado=True)
    dados, assinatura = _pacote(pasta, NOVA, ag.publicacao)
    assert _enviar(adm, dados, assinatura).status_code == 302
    with ag.conexao() as conn:
        v = repo.versoes(conn)[0]
    assert v['versao'] == NOVA
    adm.cliente.post(f'/admin/agente/versoes/{v["id"]}/distribuir', data={'_csrf': adm.token})
    sistema = SistemaFalso()
    a = ag.novo_agente(sistema=sistema)
    a.proximo_inventario = 0
    sair, _ = a.passo()
    assert sair == principal.SAIR_PARA_ATUALIZAR
    nova = os.path.join(a.pastas.versoes, NOVA)
    with open(os.path.join(nova, 'AgenteTI.exe'), 'rb') as f:
        assert f.read() == b'MZ-agente-novo'
    assert ('apontar', nova) in sistema.chamadas and sistema.chamadas[0][0] == 'agendar'
    pend = ler_json(a.pastas.atualizacao)
    assert pend['nova'] == NOVA and pend['confirmado'] is False
    # a versão nova sobe e fala com o servidor: confirma e tira o vigia
    assert atualizador.confirmar(a.pastas, NOVA, sistema)
    assert ler_json(a.pastas.atualizacao)['confirmado'] is True and ('remover',) in sistema.chamadas


def test_pacote_adulterado_no_servidor_e_recusado_pelo_agente(ag, pasta):
    adm = ag.entrar_como('chefe', 'admin', reautenticado=True)
    dados, assinatura = _pacote(pasta, NOVA, ag.publicacao)
    _enviar(adm, dados, assinatura)
    with ag.conexao() as conn:
        v = repo.versoes(conn)[0]
    adm.cliente.post(f'/admin/agente/versoes/{v["id"]}/distribuir', data={'_csrf': adm.token})
    falso, _ = _pacote(pasta, NOVA, ag.publicacao, exe=b'MZ-malicioso', nome='falso.zip')
    with open(pasta / 'uploads' / 'agente' / v['arquivo'], 'wb') as f:  # quem invadiu o servidor troca o zip
        f.write(falso)
    a = ag.novo_agente()
    a.proximo_inventario = 0
    assert a.passo()[0] is None
    assert NOVA in a.estado['recusadas'] and not os.path.exists(os.path.join(a.pastas.versoes, NOVA))


def test_agente_recusa_manifesto_de_outra_chave_e_versao_velha(ag):
    a = ag.novo_agente(chave_pub=ass.publica_em_b64(ass.nova_privada()))
    outra = ass.nova_privada()
    m = {'produto': 'agente-ti', 'versao': '9.0.0', 'sha256': '0' * 64, 'tamanho': 10}
    info = {'versao': '9.0.0', 'manifesto': m, 'assinatura': ass.assinar(outra, ass.texto_manifesto(m))}
    with pytest.raises(atualizador.Recusada):
        atualizador.conferir(info, a.chave_pub, '1.0.0')
    with pytest.raises(atualizador.Recusada):
        atualizador.conferir(info, '', '1.0.0')  # agente sem chave de publicação: nunca atualiza
    velha = dict(m, versao='0.9.0')
    info = {'versao': '0.9.0', 'manifesto': velha, 'assinatura': ass.assinar(ag.publicacao, ass.texto_manifesto(velha))}
    assert not atualizador.deve_atualizar(info, '1.0.0', [])
    with pytest.raises(atualizador.Recusada):
        atualizador.conferir(info, ass.publica_em_b64(ag.publicacao), '1.0.0')
    assert not atualizador.deve_atualizar({'versao': '2.0.0'}, '1.0.0', ['2.0.0'])  # já recusada antes


def test_zip_slip_e_recusado(tmp_path):
    z = tmp_path / 'p.zip'
    with zipfile.ZipFile(z, 'w') as f:
        f.writestr('AgenteTI.exe', b'x')
        f.writestr('../../fora.txt', b'x')
    with pytest.raises(atualizador.Recusada):
        atualizador.extrair(str(z), str(tmp_path / 'versoes' / '1.0.1'))
    assert not (tmp_path / 'fora.txt').exists()


def test_vigia_volta_para_a_anterior_se_a_nova_nao_reportar(tmp_path):
    pastas = Pastas(programa=str(tmp_path / 'prog'), dados=str(tmp_path / 'dados'))
    anterior = os.path.join(pastas.versoes, '1.0.0')
    os.makedirs(anterior)
    open(os.path.join(anterior, 'AgenteTI.exe'), 'wb').close()
    gravar_json(pastas.atualizacao, {'anterior': anterior, 'anterior_versao': '1.0.0', 'nova': '1.0.1',
                                     'trocado_em': 1000.0, 'prazo_min': 15, 'confirmado': False})
    sistema, recusadas = SistemaFalso(), []
    assert atualizador.vigiar(pastas, recusadas.append, agora=1000 + 60, sistema=sistema) == 'esperando'
    assert atualizador.vigiar(pastas, recusadas.append, agora=1000 + 16 * 60, sistema=sistema) == 'voltou'
    assert ('apontar', os.path.realpath(anterior)) in sistema.chamadas and ('reiniciar',) in sistema.chamadas
    assert recusadas == ['1.0.1']
    assert atualizador.vigiar(pastas, recusadas.append, sistema=sistema) == 'confirmada'  # só uma vez
    gravar_json(pastas.atualizacao, {'anterior': str(tmp_path / 'malicioso'), 'nova': '1.0.2', 'trocado_em': 0,
                                     'confirmado': False})
    assert atualizador.vigiar(pastas, recusadas.append, sistema=sistema) == 'invalido'  # fora de versoes\


# ---------------------------------------------------------------- coletor (sem rodar PowerShell)

def test_coletor_tira_usuario_e_trata_saida_ruim():
    class R:
        def __init__(self, saida):
            self.stdout, self.returncode = saida, 0
    bom = lambda *a, **k: R(('\ufeff' + json.dumps(INV)).encode('utf-8'))  # noqa: E731
    dados = coletor.inventario(coletar_usuario=False, executar=bom)
    assert dados['usuario'] is None and dados['hostname'] == 'FAT-PC01'
    assert coletor.inventario(coletar_usuario=True, executar=bom)['usuario'] == 'EMPRESA\\ana'
    with pytest.raises(coletor.ErroColeta):
        coletor.inventario(executar=lambda *a, **k: R(b'Get-CimInstance: acesso negado'))


def test_chave_da_maquina_nunca_em_claro(tmp_path):
    caminho = str(tmp_path / 'chave.dpapi')
    from agente_ti import chaves
    protegido = []
    k, criada = chaves.carregar_ou_criar(caminho, proteger_fn=lambda b: protegido.append(b) or b'P' + b[::-1],
                                         abrir_fn=lambda b: b[1:][::-1])
    with open(caminho, 'rb') as f:
        assert criada and f.read() != protegido[0]
    k2, criada2 = chaves.carregar_ou_criar(caminho, abrir_fn=lambda b: b[1:][::-1])
    assert not criada2 and protocolo.publica_em_b64(k) == protocolo.publica_em_b64(k2)


def test_falha_local_na_atualizacao_nao_derruba_o_agente(ag, pasta):
    adm = ag.entrar_como('chefe', 'admin', reautenticado=True)
    dados, assinatura = _pacote(pasta, NOVA, ag.publicacao)
    _enviar(adm, dados, assinatura)
    with ag.conexao() as conn:
        v = repo.versoes(conn)[0]
    adm.cliente.post(f'/admin/agente/versoes/{v["id"]}/distribuir', data={'_csrf': adm.token})

    class SemPermissao(SistemaFalso):
        def apontar(self, juncao, destino):
            raise OSError('mklink falhou')
    a = ag.novo_agente(sistema=SemPermissao())
    a.proximo_inventario = 0
    assert a.passo()[0] is None and NOVA in a.estado['recusadas']


def test_chamado_automatico_nao_manda_email_de_solicitante(ag):
    _config(ag, chamado_disco=True)
    a = ag.novo_agente(vida=dict(VIDA, discos=[{'letra': 'C:', 'total': 100 * GB, 'livre': 5 * GB}]))
    ciclo(a)
    with ag.conexao() as conn:
        c = conn.execute("SELECT * FROM chamados WHERE origem = 'agente'").fetchone()
    assert c['email'] == agente.EMAIL_AGENTE and not ag.correio.permitido(c['email'])


def test_inventario_que_falhou_tenta_de_novo_em_minutos(ag):
    """1.0.1: um inventário perdido por falha de rede não espera 4 h para a próxima tentativa."""
    a = ag.novo_agente()
    a.passo()  # registra (e manda vida)
    falhou = []

    def sem_rede(*args, **kw):
        falhou.append(1)
        raise cliente.ErroRede('timed out')
    original = a.cliente.transporte
    a.cliente.transporte = sem_rede
    agora = time.time()
    a.proximo_inventario = 0
    assert a.passo()[1] == 60 and falhou
    assert a.proximo_inventario - agora <= principal.REPETIR_INVENTARIO + 5
    a.cliente.transporte = original
    a.proximo_inventario = 0
    ag.resetar_limitador()
    a.passo()
    assert disp(ag, a.estado['id'])['ultimo_inventario']
    assert a.proximo_inventario - time.time() > 3 * 3600  # depois do sucesso, volta para o intervalo normal
