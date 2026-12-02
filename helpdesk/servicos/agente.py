"""Agente das máquinas (fase 05): registro, autenticação dos pedidos, vida/inventário, histórico de mudanças, vínculo
com o equipamento, revogação e alertas proativos. Esta fase só LÊ as máquinas (ações remotas: fase 06).

Segurança (docs/seguranca.md, ADR 0012):
- registro só com código gerado pelo admin (único com validade curta, ou de lote revogável); no banco só o SHA-256;
- cada pedido assinado (Ed25519) com a chave do dispositivo: método, caminho, id, horário, nonce e SHA-256 do corpo;
  o servidor recusa assinatura inválida, relógio fora de ±5 min e nonce repetido (replay);
- tudo o que chega é validado e cortado (tamanho de texto e de listas) antes de gravar: o JSON do agente nunca é
  confiável, nem para a tela (os templates escapam tudo).
"""
import hashlib
import json
import re
import secrets
from datetime import UTC, datetime, timedelta

from ..datas import FORMATO, agora, ha, ler_data
from ..db import travar
from ..db.repositorios import agente as repo
from ..db.repositorios import chamados as repo_chamados
from ..db.repositorios import equipamentos as repo_eq
from ..seguranca import assinatura as ass
from .auditoria import SISTEMA, auditar

JANELA_S = 300            # relógio do agente pode estar até 5 min adiantado/atrasado
NONCE_MIN = 15            # nonces guardados por mais tempo que a janela (ida + volta)
ONLINE_MIN = 3            # vida a cada ~1 min: sem sinal há 3 min = offline
LIMITE_VIDA = 32 * 1024
LIMITE_INVENTARIO = 1024 * 1024
LIMITE_REGISTRO = 8 * 1024
FOLGA_DISCO = 5           # alerta de disco abre abaixo de N% e só fecha acima de N + 5% (não pisca)
# Solicitante dos chamados automáticos: domínio .invalid (fora de EMAIL_DOMINIOS), então nenhum e-mail de
# "seu chamado" sai para ele, e ele não aparece em "Meus chamados" de ninguém.
EMAIL_AGENTE = 'agente-das-maquinas@helpdesk.invalid'
REABRIR_HORAS = 24        # alerta que volta em menos de 24 h reabre o mesmo (sem chamado novo)
ALFABETO = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # sem 0/O, 1/I
RE_NONCE = re.compile(r'^[A-Za-z0-9_-]{16,64}$')
RE_ID = re.compile(r'^[a-f0-9]{32}$')
RE_VERSAO = re.compile(r'^\d{1,4}\.\d{1,4}\.\d{1,4}$')

NOMES_REGRA = {'disco': 'Disco quase cheio', 'antivirus': 'Antivírus desligado ou desatualizado',
               'smart': 'Disco com defeito (SMART)', 'offline': 'Sem contato'}


class Erro(Exception):
    """Pedido do agente recusado. `codigo` vai no JSON da resposta; `status` é o HTTP."""

    def __init__(self, status, codigo, mensagem):
        super().__init__(mensagem)
        self.status, self.codigo, self.mensagem = status, codigo, mensagem


class ErroTela(Exception):
    """Pedido da tela do TI inválido: a mensagem vai para a tela."""


# ---------------------------------------------------------------- chave do servidor

def chave_servidor(conn, cfg):
    """Privada do servidor (assina as respostas). AGENTE_CHAVE_SERVIDOR (.env) vence; senão a do banco, gerada na
    primeira vez. -> (privada, publica_b64, origem)"""
    if cfg.agente_chave_servidor:
        privada = ass.privada_de_b64(cfg.agente_chave_servidor)
        return privada, ass.publica_em_b64(privada), 'env'
    r = repo.chave_servidor(conn)
    if r is None:
        nova = ass.nova_privada()
        repo.gravar_chave_servidor(conn, ass.privada_em_b64(nova), ass.publica_em_b64(nova))
        r = repo.chave_servidor(conn)
    return ass.privada_de_b64(r['privada']), r['publica'], 'banco'


# ---------------------------------------------------------------- configuração do agente (tela do admin)

def config_agente(conn):
    from . import configuracoes
    return configuracoes.obter(conn, 'agente')


# ---------------------------------------------------------------- códigos de registro

def _normalizar_codigo(texto):
    return re.sub(r'[^A-Z0-9]', '', (texto or '').upper())


def _hash_codigo(texto):
    return hashlib.sha256(_normalizar_codigo(texto).encode()).hexdigest()


def gerar_codigo(conn, ator, tipo, rotulo='', validade_horas=None, usos_max=None):
    """Novo código de registro. Único: 1 máquina, vale 24 h (padrão). Lote: até N máquinas, vale até 30 dias.
    -> código em texto (mostrado uma vez só)."""
    if tipo not in ('unico', 'lote'):
        raise ErroTela('Escolha o tipo do código.')
    rotulo = ' '.join((rotulo or '').split())[:80] or None
    if tipo == 'unico':
        horas, usos, grupos = _faixa(validade_horas, 24, 1, 72, 'Validade'), 1, 3
    else:
        horas, grupos = _faixa(validade_horas, 7 * 24, 1, 30 * 24, 'Validade'), 5
        usos = _faixa(usos_max, 40, 1, 500, 'Número de máquinas')
    corpo = ''.join(secrets.choice(ALFABETO) for _ in range(grupos * 4))
    codigo = ('LOTE-' if tipo == 'lote' else '') + '-'.join(corpo[i:i + 4] for i in range(0, len(corpo), 4))
    expira = (datetime.now(UTC) + timedelta(hours=horas)).strftime(FORMATO)
    rid = repo.inserir_registro(conn, tipo, _hash_codigo(codigo), corpo[-4:], rotulo, usos, expira, ator.usuario)
    auditar(conn, ator, 'agente.codigo.gerar', 'agente_registro', rid, None,
            {'tipo': tipo, 'rotulo': rotulo, 'usos_max': usos, 'expira_em': expira, 'final': corpo[-4:]})
    return codigo


def _faixa(valor, padrao, minimo, maximo, nome):
    if valor in (None, ''):
        return padrao
    try:
        n = int(str(valor).strip())
    except ValueError:
        raise ErroTela(f'{nome}: informe um número.') from None
    if not minimo <= n <= maximo:
        raise ErroTela(f'{nome}: use de {minimo} a {maximo}.')
    return n


def revogar_codigo(conn, ator, registro_id):
    if not repo.revogar_registro(conn, registro_id, ator.usuario):
        return False
    auditar(conn, ator, 'agente.codigo.revogar', 'agente_registro', registro_id)
    return True


def situacao_codigo(r):
    if r['revogado_em']:
        return 'revogado'
    if r['usos'] >= r['usos_max']:
        return 'usado'
    if r['expira_em'] <= agora():
        return 'vencido'
    return 'valendo'


# ---------------------------------------------------------------- pedidos assinados

def _tempo_ok(tempo_txt, agora_s=None):
    try:
        tempo = int(tempo_txt)
    except (TypeError, ValueError):
        return False
    agora_s = agora_s if agora_s is not None else datetime.now(UTC).timestamp()
    return abs(agora_s - tempo) <= JANELA_S


def _cabecalhos(h):
    return (h.get('X-Agente-Id', ''), h.get('X-Agente-Tempo', ''), h.get('X-Agente-Nonce', ''),
            h.get('X-Agente-Assinatura', ''))


def ler_json(corpo):
    try:
        dados = json.loads(corpo.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        raise Erro(400, 'json', 'Corpo não é JSON válido.') from None
    if not isinstance(dados, dict):
        raise Erro(400, 'json', 'Corpo precisa ser um objeto JSON.')
    return dados


def autenticar(conn, metodo, caminho, cabecalhos, corpo, agora_s=None):
    """Confere a assinatura do pedido. -> linha do dispositivo. Levanta Erro (401 assinatura/relógio/replay,
    403 revogado)."""
    did, tempo, nonce, assinatura = _cabecalhos(cabecalhos)
    if not RE_ID.match(did or '') or not RE_NONCE.match(nonce or ''):
        raise Erro(401, 'assinatura', 'Pedido sem identificação válida.')
    disp = repo.dispositivo(conn, did)
    if disp is None:
        raise Erro(401, 'assinatura', 'Dispositivo desconhecido ou assinatura inválida.')
    texto = ass.texto_pedido(metodo, caminho, did, tempo, nonce, corpo)
    if not ass.confere(disp['chave_publica'], texto, assinatura):
        raise Erro(401, 'assinatura', 'Dispositivo desconhecido ou assinatura inválida.')
    if disp['revogado_em']:
        raise Erro(403, 'revogado', 'Dispositivo revogado pelo TI.')
    if not _tempo_ok(tempo, agora_s):
        raise Erro(401, 'relogio', 'Relógio da máquina fora da janela de 5 minutos.')
    travar(conn)
    if not repo.usar_nonce(conn, did, nonce):
        raise Erro(401, 'replay', 'Pedido repetido.')
    return disp


def registrar(conn, caminho, cabecalhos, corpo, ip, agora_s=None):
    """Registro (enrolamento): código do admin + chave pública nova, assinado com a própria chave (prova de que o
    agente tem a privada). -> (dispositivo_id, hostname)"""
    _, tempo, nonce, assinatura = _cabecalhos(cabecalhos)
    dados = ler_json(corpo)
    chave = dados.get('chave_publica')
    if not isinstance(chave, str) or ass.publica_de_b64(chave) is None or not RE_NONCE.match(nonce or ''):
        raise Erro(400, 'pedido', 'Chave pública ou nonce inválidos.')
    if not ass.confere(chave, ass.texto_pedido('POST', caminho, '', tempo, nonce, corpo), assinatura):
        raise Erro(401, 'assinatura', 'Assinatura inválida.')
    if not _tempo_ok(tempo, agora_s):
        raise Erro(401, 'relogio', 'Relógio da máquina fora da janela de 5 minutos.')
    travar(conn)
    r = repo.registro_por_hash(conn, _hash_codigo(dados.get('codigo') if isinstance(dados.get('codigo'), str) else ''))
    if r is None or not repo.usar_registro(conn, r['id']):
        raise Erro(401, 'codigo', 'Código de registro inválido, vencido ou já usado. Peça um novo ao TI.')
    if repo.chave_ja_usada(conn, chave):
        raise Erro(409, 'chave', 'Esta chave já foi registrada.')
    did = secrets.token_hex(16)
    hostname = _txt(dados.get('hostname'), 63) or 'sem-nome'
    versao = dados.get('versao') if RE_VERSAO.match(str(dados.get('versao') or '')) else None
    repo.inserir_dispositivo(conn, did, chave, r['id'], hostname, versao, (ip or '')[:45])
    repo.usar_nonce(conn, did, nonce)
    auditar(conn, _ator_agente(ip, hostname), 'agente.registrar', 'dispositivo', did, None,
            {'hostname': hostname, 'versao': versao, 'registro_id': r['id'], 'codigo_final': r['final']})
    return did, hostname


def _ator_agente(ip, nome=None):
    from .auditoria import Ator
    return Ator('agente', 'agente', ip, nome)


# ---------------------------------------------------------------- validação do que o agente manda

def _txt(valor, limite=200):
    if valor is None or isinstance(valor, (dict, list)):
        return None
    texto = ' '.join(str(valor).split())[:limite]
    return texto or None


def _int(valor, minimo=0, maximo=2 ** 62):
    if isinstance(valor, bool):
        return None
    try:
        n = int(valor)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if minimo <= n <= maximo else None


def _bool(valor):
    return valor if isinstance(valor, bool) else None


def _lista(valor, limite):
    return valor[:limite] if isinstance(valor, list) else []


def _textos(valor, limite_itens, limite_txt=60):
    return [t for t in (_txt(v, limite_txt) for v in _lista(valor, limite_itens)) if t]


def _data(valor):
    """Data/hora do agente (ISO, UTC ou com fuso) -> texto UTC do banco, ou None."""
    texto = _txt(valor, 40)
    if not texto:
        return None
    try:
        dt = datetime.fromisoformat(texto.replace('Z', '+00:00'))
    except ValueError:
        return None
    dt = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime(FORMATO)


def _discos(valor):
    saida = []
    for d in _lista(valor, 26):
        if not isinstance(d, dict):
            continue
        total, livre = _int(d.get('total')), _int(d.get('livre'))
        letra = _txt(d.get('letra'), 3)
        if not letra or not total:
            continue
        saida.append({'letra': letra.upper().rstrip(':\\') + ':', 'rotulo': _txt(d.get('rotulo'), 40),
                      'sistema_arquivos': _txt(d.get('sistema_arquivos'), 10), 'total': total,
                      'livre': min(livre or 0, total)})
    return saida


def normalizar_vida(dados):
    return {
        'uptime_s': _int(dados.get('uptime_s')),
        'ram_total': _int(dados.get('ram_total')),
        'ram_livre': _int(dados.get('ram_livre')),
        'discos': _discos(dados.get('discos')),
        'ips': _textos(dados.get('ips'), 16, 45),
        'versao': dados.get('versao') if RE_VERSAO.match(str(dados.get('versao') or '')) else None,
    }


def _rede(valor):
    saida = []
    for a in _lista(valor, 16):
        if not isinstance(a, dict):
            continue
        tipo = a.get('tipo') if a.get('tipo') in ('wifi', 'cabo', 'outro') else 'outro'
        saida.append({'nome': _txt(a.get('nome'), 80), 'descricao': _txt(a.get('descricao'), 120),
                      'mac': _txt(a.get('mac'), 20), 'ips': _textos(a.get('ips'), 8, 45),
                      'mascaras': _textos(a.get('mascaras'), 8, 45), 'gateway': _textos(a.get('gateway'), 4, 45),
                      'dns': _textos(a.get('dns'), 6, 45), 'dhcp': _bool(a.get('dhcp')), 'tipo': tipo,
                      'velocidade': _int(a.get('velocidade')), 'ssid': _txt(a.get('ssid'), 40)})
    return saida


def normalizar_inventario(dados, coletar_usuario):
    cpu = dados.get('cpu') if isinstance(dados.get('cpu'), dict) else {}
    so = dados.get('so') if isinstance(dados.get('so'), dict) else {}
    av = dados.get('antivirus') if isinstance(dados.get('antivirus'), dict) else {}
    defender = av.get('defender') if isinstance(av.get('defender'), dict) else None
    return {
        'hostname': _txt(dados.get('hostname'), 63),
        'usuario': _txt(dados.get('usuario'), 120) if coletar_usuario else None,
        'fabricante': _txt(dados.get('fabricante'), 80),
        'modelo': _txt(dados.get('modelo'), 120),
        'serie': _txt(dados.get('serie'), 60),
        'cpu': {'nome': _txt(cpu.get('nome'), 120), 'nucleos': _int(cpu.get('nucleos'), 0, 1024),
                'threads': _int(cpu.get('threads'), 0, 4096)},
        'ram_bytes': _int(dados.get('ram_bytes')),
        'discos': _discos(dados.get('discos')),
        'discos_fisicos': [
            {'modelo': _txt(d.get('modelo'), 80), 'tipo': _txt(d.get('tipo'), 20), 'tamanho': _int(d.get('tamanho')),
             'saude': _txt(d.get('saude'), 30), 'status': _txt(d.get('status'), 40)}
            for d in _lista(dados.get('discos_fisicos'), 16) if isinstance(d, dict)],
        'so': {'nome': _txt(so.get('nome'), 120), 'versao': _txt(so.get('versao'), 40), 'build': _txt(so.get('build'), 40),
               'exibicao': _txt(so.get('exibicao'), 20), 'arquitetura': _txt(so.get('arquitetura'), 20),
               'instalado_em': _data(so.get('instalado_em'))},
        'atualizacoes': [{'id': _txt(u.get('id'), 20), 'descricao': _txt(u.get('descricao'), 60),
                          'instalada_em': _data(u.get('instalada_em'))}
                         for u in _lista(dados.get('atualizacoes'), 20) if isinstance(u, dict)],
        'antivirus': {
            'produtos': [{'nome': _txt(p.get('nome'), 80), 'ativo': _bool(p.get('ativo')),
                          'atualizado': _bool(p.get('atualizado'))}
                         for p in _lista(av.get('produtos'), 8) if isinstance(p, dict)],
            'defender': None if defender is None else {
                'ativo': _bool(defender.get('ativo')), 'tempo_real': _bool(defender.get('tempo_real')),
                'definicoes_em': _data(defender.get('definicoes_em')),
                'versao_definicoes': _txt(defender.get('versao_definicoes'), 40)},
        },
        'rede': _rede(dados.get('rede')),
        'uptime_s': _int(dados.get('uptime_s')),
        'impressoras': [{'nome': _txt(p.get('nome'), 120), 'driver': _txt(p.get('driver'), 120),
                         'porta': _txt(p.get('porta'), 80), 'padrao': _bool(p.get('padrao')),
                         'rede': _bool(p.get('rede')), 'fila': _int(p.get('fila'), 0, 100000),
                         'status': _txt(p.get('status'), 40)}
                        for p in _lista(dados.get('impressoras'), 40) if isinstance(p, dict)],
        'software': sorted(
            ({'nome': _txt(s.get('nome'), 150), 'versao': _txt(s.get('versao'), 50), 'editor': _txt(s.get('editor'), 80)}
             for s in _lista(dados.get('software'), 3000) if isinstance(s, dict) and _txt(s.get('nome'), 150)),
            key=lambda s: s['nome'].lower()),
        'eventos': [{'log': _txt(e.get('log'), 20), 'fonte': _txt(e.get('fonte'), 80), 'id': _int(e.get('id'), 0, 2 ** 32),
                     'nivel': _txt(e.get('nivel'), 12), 'quantidade': _int(e.get('quantidade'), 0, 10 ** 6),
                     'ultimo_em': _data(e.get('ultimo_em')), 'mensagem': _txt(e.get('mensagem'), 200)}
                    for e in _lista(dados.get('eventos'), 30) if isinstance(e, dict)],
    }


def disco_livre_pct(discos):
    pcts = [d['livre'] * 100 / d['total'] for d in discos or () if d.get('total')]
    return round(min(pcts), 1) if pcts else None


def antivirus_ok(inv, dias):
    av = (inv or {}).get('antivirus') or {}
    d = av.get('defender')
    limite = ha(dias)
    if d and d.get('ativo') and d.get('tempo_real') and (d.get('definicoes_em') or '') >= limite:
        return 1
    if any(p.get('ativo') and p.get('atualizado') and 'defender' not in (p.get('nome') or '').lower()
           for p in av.get('produtos') or ()):
        return 1  # outro antivírus ativo e em dia (Central de Segurança)
    if d is None and not av.get('produtos'):
        return None
    return 0


# ---------------------------------------------------------------- vida e inventário

def receber_vida(conn, disp, dados, ip):
    vida = normalizar_vida(dados)
    repo.gravar_vida(conn, disp['id'], vida, vida['versao'] or disp['versao_agente'], (ip or '')[:45],
                     disco_livre_pct(vida['discos']))
    atual = repo.dispositivo(conn, disp['id'])
    avaliar_alertas(conn, atual)
    return vida


def receber_inventario(conn, disp, dados, ip, cfg_agente):
    inv = normalizar_inventario(dados, cfg_agente['coletar_usuario'])
    antigo = json.loads(disp['inventario']) if disp['inventario'] else None
    if antigo is None:
        repo.inserir_mudanca(conn, disp['id'], 'inventario', None, None, 'Primeiro inventário recebido.')
    else:
        for campo, de, para, texto in mudancas_entre(antigo, inv):
            repo.inserir_mudanca(conn, disp['id'], campo, de, para, texto)
    so = inv['so']
    colunas = {
        'hostname': inv['hostname'] or disp['hostname'], 'serie': inv['serie'], 'fabricante': inv['fabricante'],
        'modelo': inv['modelo'], 'so': ' '.join(filter(None, (so['nome'], so['exibicao']))) or None,
        'usuario': inv['usuario'], 'disco_livre_pct': disco_livre_pct(inv['discos']),
        'antivirus_ok': antivirus_ok(inv, cfg_agente['antivirus_dias']),
    }
    versao = dados.get('versao') if RE_VERSAO.match(str(dados.get('versao') or '')) else disp['versao_agente']
    repo.gravar_inventario(conn, disp['id'], inv, colunas, versao, (ip or '')[:45])
    avaliar_alertas(conn, repo.dispositivo(conn, disp['id']), cfg_agente)
    return inv


def gb(n):
    if not n:
        return '0 GB'
    v = n / 1024 ** 3
    return f'{v:.0f} GB' if v >= 10 else f'{v:.1f} GB'.replace('.', ',')


def _ips(inv):
    return sorted({ip for a in inv.get('rede') or () for ip in a.get('ips') or () if ':' not in ip})


def _so_txt(so):
    so = so or {}
    return ' '.join(filter(None, (so.get('nome'), so.get('exibicao'), f'build {so["build"]}' if so.get('build') else None)))


def _resumo_nomes(nomes, limite=5):
    nomes = sorted(nomes)
    texto = ', '.join(nomes[:limite])
    return texto + (f' e mais {len(nomes) - limite}' if len(nomes) > limite else '')


def mudancas_entre(antigo, novo):
    """O que mudou entre dois inventários, em linguagem simples. -> [(campo, de, para, texto)]"""
    saida = []

    def simples(campo, rotulo, de, para):
        if de != para and (de or para):
            saida.append((campo, de, para, f'{rotulo}: {de or "—"} → {para or "—"}'))

    simples('hostname', 'Nome da máquina', antigo.get('hostname'), novo.get('hostname'))
    simples('modelo', 'Modelo', ' '.join(filter(None, (antigo.get('fabricante'), antigo.get('modelo')))) or None,
            ' '.join(filter(None, (novo.get('fabricante'), novo.get('modelo')))) or None)
    simples('serie', 'Nº de série', antigo.get('serie'), novo.get('serie'))
    simples('cpu', 'Processador', (antigo.get('cpu') or {}).get('nome'), (novo.get('cpu') or {}).get('nome'))
    ra, rn = antigo.get('ram_bytes'), novo.get('ram_bytes')
    if ra and rn and abs(ra - rn) > 256 * 1024 ** 2:  # ignora a variação de memória reservada
        saida.append(('ram', gb(ra), gb(rn), f'RAM {gb(ra)} → {gb(rn)}'))
    da = {d['letra']: d['total'] for d in antigo.get('discos') or ()}
    dn = {d['letra']: d['total'] for d in novo.get('discos') or ()}
    for letra in sorted(set(da) | set(dn)):
        a, n = da.get(letra), dn.get(letra)
        if a and n and abs(a - n) > 1024 ** 3:
            saida.append(('disco', gb(a), gb(n), f'Disco {letra} {gb(a)} → {gb(n)}'))
        elif a and not n:
            saida.append(('disco', letra, None, f'Disco {letra} não aparece mais'))
        elif n and not a:
            saida.append(('disco', None, letra, f'Disco {letra} novo ({gb(n)})'))
    simples('so', 'Windows', _so_txt(antigo.get('so')) or None, _so_txt(novo.get('so')) or None)
    ia, inn = _ips(antigo), _ips(novo)
    if ia != inn:
        saida.append(('ip', ', '.join(ia), ', '.join(inn), f'IP mudou: {", ".join(ia) or "—"} → {", ".join(inn) or "—"}'))
    ma = sorted({a.get('mac') for a in antigo.get('rede') or () if a.get('mac')})
    mn = sorted({a.get('mac') for a in novo.get('rede') or () if a.get('mac')})
    if ma != mn:
        saida.append(('mac', ', '.join(ma), ', '.join(mn), 'Placa de rede trocada (MAC mudou)'))
    ava = sorted({p.get('nome') for p in ((antigo.get('antivirus') or {}).get('produtos') or ()) if p.get('nome')})
    avn = sorted({p.get('nome') for p in ((novo.get('antivirus') or {}).get('produtos') or ()) if p.get('nome')})
    if ava != avn:
        simples('antivirus', 'Antivírus', ', '.join(ava) or None, ', '.join(avn) or None)
    sa = {s['nome'] for s in antigo.get('software') or ()}
    sn = {s['nome'] for s in novo.get('software') or ()}
    if sn - sa:
        saida.append(('software', None, str(len(sn - sa)),
                      f'{len(sn - sa)} programa(s) instalado(s): {_resumo_nomes(sn - sa)}'))
    if sa - sn:
        saida.append(('software', str(len(sa - sn)), None,
                      f'{len(sa - sn)} programa(s) removido(s): {_resumo_nomes(sa - sn)}'))
    pa = {p['nome'] for p in antigo.get('impressoras') or () if p.get('nome')}
    pn = {p['nome'] for p in novo.get('impressoras') or () if p.get('nome')}
    if pn - pa:
        saida.append(('impressora', None, _resumo_nomes(pn - pa, 3), f'Impressora adicionada: {_resumo_nomes(pn - pa, 3)}'))
    if pa - pn:
        saida.append(('impressora', _resumo_nomes(pa - pn, 3), None, f'Impressora removida: {_resumo_nomes(pa - pn, 3)}'))
    return [(c, (de or '')[:200] or None, (para or '')[:200] or None, t[:300]) for c, de, para, t in saida]


# ---------------------------------------------------------------- resposta ao agente (configuração e atualização)

def _versao_tupla(v):
    try:
        return tuple(int(x) for x in str(v).split('.'))
    except ValueError:
        return (0,)


def resposta_config(conn, disp, cfg_agente):
    """O que o agente precisa saber a cada vida: intervalos, coleta do usuário e, se houver, a versão nova."""
    saida = {'intervalo_vida_s': 60, 'intervalo_inventario_min': cfg_agente['intervalo_inventario_min'],
             'coletar_usuario': bool(cfg_agente['coletar_usuario']), 'atualizacao': None}
    alvo = repo.versao_alvo(conn)
    if alvo and _versao_tupla(alvo['versao']) > _versao_tupla(disp['versao_agente'] or '0'):
        saida['atualizacao'] = {'versao': alvo['versao'], 'manifesto': json.loads(alvo['manifesto']),
                                'assinatura': alvo['assinatura'],
                                'caminho': f'/api/agente/v1/atualizacao/{alvo["versao"]}'}
    return saida


# ---------------------------------------------------------------- telas: situação, lista, vínculo, revogação

def online(disp):
    return bool(disp.get('ultima_vida')) and disp['ultima_vida'] >= ha(minutos=ONLINE_MIN)


def preparar(disp):
    """Linha do banco -> dict para os templates (JSON aberto, situação calculada)."""
    d = dict(disp)
    d['inventario'] = json.loads(d['inventario']) if d.get('inventario') else None
    d['vida'] = json.loads(d['vida']) if d.get('vida') else None
    d['online'] = online(d)
    vida = d['vida'] or {}
    total, livre = vida.get('ram_total'), vida.get('ram_livre')
    d['ram_uso_pct'] = round((total - livre) * 100 / total) if total and livre is not None else None
    d['discos_agora'] = vida.get('discos') or (d['inventario'] or {}).get('discos') or []
    for a in (d['inventario'] or {}).get('rede') or ():  # IPv4 separado para a tela (o IPv6 fica no JSON)
        a['ipv4'] = [ip for ip in a.get('ips') or () if ':' not in ip]
        a['gateway4'] = [g for g in a.get('gateway') or () if ':' not in g]
        a['mascara4'] = next((m for m in a.get('mascaras') or () if '.' in m), None)
    return d


def filtrar(lista, situacao, cfg_agente):
    if situacao == 'online':
        return [d for d in lista if online(d)]
    if situacao == 'offline':
        limite = ha(cfg_agente['offline_dias'])
        return [d for d in lista if not d.get('ultima_vida') or d['ultima_vida'] < limite]
    if situacao == 'disco':
        return [d for d in lista if d.get('disco_livre_pct') is not None
                and d['disco_livre_pct'] < cfg_agente['disco_min_pct']]
    if situacao == 'antivirus':
        return [d for d in lista if d.get('antivirus_ok') == 0]
    if situacao == 'sem_vinculo':
        return [d for d in lista if not d.get('equipamento_codigo')]
    if situacao == 'alertas':
        return [d for d in lista if d.get('alertas')]
    return lista


def resumo(lista, cfg_agente):
    return {'total': len(lista), 'online': len(filtrar(lista, 'online', cfg_agente)),
            'offline': len(filtrar(lista, 'offline', cfg_agente)),
            'alertas': len(filtrar(lista, 'alertas', cfg_agente)),
            'sem_vinculo': len(filtrar(lista, 'sem_vinculo', cfg_agente))}


def sugestoes(conn, disp):
    """Equipamentos que parecem ser esta máquina: mesmo nº de série, mesmo IP ou nome parecido (sem vínculo)."""
    achados = {}
    serie = (disp['serie'] or '').strip()
    if serie:
        for r in conn.execute('SELECT * FROM equipamentos WHERE upper(trim(serie)) = upper(?) AND ativo = 1', (serie,)):
            achados.setdefault(r['codigo'], (dict(r), 'mesmo nº de série'))
    ips = set(_ips(json.loads(disp['inventario'])) if disp['inventario'] else ()) | {disp['ultimo_ip'] or ''}
    for ip in filter(None, ips):
        for r in conn.execute('SELECT * FROM equipamentos WHERE trim(ip) = ? AND ativo = 1', (ip,)):
            achados.setdefault(r['codigo'], (dict(r), 'mesmo IP'))
    host = (disp['hostname'] or '').strip()
    if len(host) >= 3:
        for r in conn.execute("SELECT * FROM equipamentos WHERE ativo = 1 AND (upper(nome) LIKE upper(?) OR "
                              "upper(observacao) LIKE upper(?))", (f'%{host}%', f'%{host}%')):
            achados.setdefault(r['codigo'], (dict(r), 'nome parecido'))
    ocupados = {r[0] for r in conn.execute('SELECT equipamento_codigo FROM dispositivos WHERE equipamento_codigo IS '
                                           'NOT NULL AND id <> ?', (disp['id'],))}
    return [{'eq': eq, 'motivo': motivo} for cod, (eq, motivo) in achados.items() if cod not in ocupados][:5]


def vincular(conn, ator, dispositivo_id, codigo):
    disp = repo.dispositivo(conn, dispositivo_id)
    if disp is None:
        raise ErroTela('Dispositivo não encontrado.')
    eq = repo_eq.obter(conn, codigo)
    if eq is None:
        raise ErroTela(f'Equipamento {repo_eq.normalizar_codigo(codigo) or "?"} não existe.')
    outro = repo.dispositivo_do_equipamento(conn, eq['codigo'])
    if outro and outro['id'] != disp['id']:
        raise ErroTela(f'{eq["codigo"]} já está ligado à máquina {outro["hostname"]}. Desvincule lá primeiro.')
    repo.vincular(conn, disp['id'], eq['codigo'], ator.usuario)
    auditar(conn, ator, 'agente.vincular', 'dispositivo', disp['id'], {'equipamento': disp['equipamento_codigo']},
            {'equipamento': eq['codigo']})
    repo.inserir_mudanca(conn, disp['id'], 'vinculo', disp['equipamento_codigo'], eq['codigo'],
                         f'Ligado ao equipamento {eq["codigo"]} por {ator.nome or ator.usuario}')
    return eq['codigo']


def desvincular(conn, ator, dispositivo_id):
    disp = repo.dispositivo(conn, dispositivo_id)
    if disp is None or not disp['equipamento_codigo']:
        return False
    repo.vincular(conn, disp['id'], None, None)
    auditar(conn, ator, 'agente.desvincular', 'dispositivo', disp['id'], {'equipamento': disp['equipamento_codigo']},
            {'equipamento': None})
    repo.inserir_mudanca(conn, disp['id'], 'vinculo', disp['equipamento_codigo'], None,
                         f'Desligado do equipamento {disp["equipamento_codigo"]} por {ator.nome or ator.usuario}')
    return True


def revogar(conn, ator, dispositivo_id):
    """O agente passa a receber 403 e para de tentar (espera longa). Os dados coletados ficam (histórico)."""
    if not repo.revogar(conn, dispositivo_id, ator.usuario):
        return False
    for a in repo.alertas_abertos(conn, dispositivo_id):
        repo.fechar_alerta(conn, a['id'])
    auditar(conn, ator, 'agente.revogar', 'dispositivo', dispositivo_id)
    return True


# ---------------------------------------------------------------- alertas proativos

def _condicoes(disp, cfg):
    """Regras -> (abrir?, fechar?, texto). Disco tem folga para não abrir/fechar a cada minuto."""
    saida = {}
    pct = disp['disco_livre_pct']
    if pct is not None:
        texto = f'Disco com só {str(pct).replace(".", ",")}% livre'
        saida['disco'] = (pct < cfg['disco_min_pct'], pct >= cfg['disco_min_pct'] + FOLGA_DISCO, texto)
    if disp['antivirus_ok'] is not None:
        saida['antivirus'] = (disp['antivirus_ok'] == 0, disp['antivirus_ok'] == 1,
                              'Antivírus desligado ou com definições antigas')
    inv = json.loads(disp['inventario']) if disp['inventario'] else None
    if inv is not None:
        ruins = [d for d in inv.get('discos_fisicos') or ()
                 if d.get('saude') and d['saude'].lower() not in ('healthy', 'saudável', 'ok')]
        saida['smart'] = (bool(ruins), not ruins,
                          'Disco com aviso de defeito: ' + ', '.join(f'{d.get("modelo") or "disco"} ({d["saude"]})'
                                                                     for d in ruins))
    if disp['ultima_vida']:  # voltou a falar: fecha o "sem contato"; abrir é a tarefa periódica
        saida['offline'] = (False, disp['ultima_vida'] >= ha(cfg['offline_dias']), '')
    return saida


def avaliar_alertas(conn, disp, cfg=None, correio=None):
    """Abre/fecha os alertas do dispositivo. Chamado automático só quando o alerta ABRE (e a regra pede)."""
    if disp is None or disp['revogado_em']:
        return []
    cfg = cfg or config_agente(conn)
    novos = []
    for regra, (abrir, fechar, texto) in _condicoes(disp, cfg).items():
        aberto = repo.alerta_aberto(conn, disp['id'], regra)
        if aberto and fechar:
            repo.fechar_alerta(conn, aberto['id'])
        elif aberto and abrir and aberto['texto'] != texto:
            repo.atualizar_alerta(conn, aberto['id'], texto)
        elif not aberto and abrir:
            recente = repo.alerta_recente_fechado(conn, disp['id'], regra, REABRIR_HORAS)
            if recente:
                repo.reabrir_alerta(conn, recente['id'], texto)
                continue
            aid = repo.abrir_alerta(conn, disp['id'], regra, texto)
            novos.append(aid)
            if cfg.get(f'chamado_{regra}'):
                repo.ligar_chamado(conn, aid, _abrir_chamado(conn, disp, regra, texto))
    return novos


def _abrir_chamado(conn, disp, regra, texto):
    from . import automacao
    eq = disp['equipamento_codigo']
    descricao = (f'[Alerta automático do agente] {NOMES_REGRA.get(regra, regra)} na máquina {disp["hostname"]}'
                 f'{" (" + eq + ")" if eq else ""}: {texto}. Este chamado foi aberto sozinho pela regra configurada '
                 'na área do TI; ele não se repete enquanto o alerta continuar aberto.')
    cid = repo_chamados.inserir(conn, 'Agente das máquinas', EMAIL_AGENTE, descricao, equipamento_codigo=eq,
                                origem='agente')
    automacao.avaliar(conn, cid)
    auditar(conn, SISTEMA, 'agente.alerta.chamado', 'chamado', cid, None, {'dispositivo': disp['id'], 'regra': regra})
    return cid



def verificar_offline(conn, cfg=None):
    """Tarefa periódica: abre "Sem contato" para quem não fala há mais de N dias (sem chamado: só a lista)."""
    cfg = cfg or config_agente(conn)
    limite = ha(cfg['offline_dias'])
    n = 0
    for d in repo.ativos(conn):
        if d['ultima_vida'] and d['ultima_vida'] < limite and not repo.alerta_aberto(conn, d['id'], 'offline'):
            visto = ler_data(d['ultima_vida'])
            dias = (datetime.now(UTC) - visto).days if visto else cfg['offline_dias']
            repo.abrir_alerta(conn, d['id'], 'offline', f'Sem contato há {dias} dias')
            n += 1
    return n
