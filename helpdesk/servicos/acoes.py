"""Ações remotas nas máquinas (fase 06): catálogo fechado, política, fila e resultado.

Regra de ouro (docs/agente.md, ADR 0013): só existe o que está no CATÁLOGO abaixo, com parâmetros validados aqui e
de novo no agente (agente/agente_ti/acoes.py). Nada de comando livre, script, PowerShell arbitrário ou
"baixar e rodar". Cada ação:

- precisa da permissão do risco (técnico: baixo/médio; administrador: alto) e, nas marcadas, de reautenticação
  (senha + app autenticador há menos de 5 min) e HTTPS;
- precisa de motivo, pode ser ligada a um chamado e entra na auditoria do pedido ao resultado;
- vai para a máquina como comando ASSINADO pela chave do servidor, montado na hora da entrega, com validade curta
  (10 min) e id aleatório que o agente nunca aceita duas vezes;
- respeita a chave geral (Admin > Ações remotas): desligada, nada é entregue e o agente recusa qualquer ação.

Com AGENTE_MODO=simulacao o comando vai marcado como simulação e o agente só registra o que faria.
"""
import base64
import binascii
import io
import ipaddress
import json
import logging
import os
import re
import secrets
import sqlite3
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from ..datas import FORMATO, agora, ler_data
from ..db import travar
from ..db.repositorios import acoes as repo
from ..db.repositorios import agente as repo_agente
from ..db.repositorios import chamados as repo_chamados
from ..db.repositorios import equipamentos as repo_eq
from ..db.repositorios import mensagens as repo_msg
from ..seguranca import assinatura as ass
from ..seguranca.permissoes import pode
from . import configuracoes
from .auditoria import SISTEMA, Ator, auditar

log = logging.getLogger(__name__)

VALIDADE_COMANDO_S = 600       # o comando assinado vale 10 min a partir da entrega
SEM_INICIO_MIN = 15            # entregue e o agente não disse nada: sem resposta
EXECUTANDO_MAX_H = 24          # reinício pode ser adiado algumas vezes; depois disso, sem resposta
LIMITE_SAIDA = 4000
LIMITE_RESULTADO = 300
LIMITE_DIAGNOSTICO = 3 * 1024 * 1024
LIMITE_MENSAGEM = 300
NOMES_DIAGNOSTICO = frozenset({'rede.txt', 'rotas.txt', 'sistema.txt', 'eventos.txt', 'discos.txt', 'impressoras.txt',
                               'agente.log'})  # o que agente/agente_ti/windows.diagnostico gera
RE_COMANDO = re.compile(r'^[a-f0-9]{32}$')
RE_MAC = re.compile(r'^[0-9A-F]{2}([:-][0-9A-F]{2}){5}$')
SITUACOES = {'aguardando': 'Aguardando a máquina', 'entregue': 'Entregue', 'executando': 'Executando',
             'concluida': 'Concluída', 'falhou': 'Falhou', 'revertida': 'Revertida', 'recusada': 'Recusada pela máquina',
             'expirada': 'Expirada', 'cancelada': 'Cancelada'}
RISCOS = {'baixo': 'Risco baixo', 'medio': 'Risco médio', 'alto': 'Risco alto'}


@dataclass(frozen=True)
class Acao:
    chave: str
    nome: str
    risco: str
    explicacao: str
    icone: str
    reautenticar: bool = False
    prazo_h: float = 24             # não entregue em N horas: expirada (a máquina pode estar desligada)
    visivel: bool = False           # o usuário da máquina vê algo na tela
    texto_colaborador: str = ''     # o que aparece no histórico do chamado do colaborador quando dá certo

    @property
    def permissao(self):
        return {'baixo': 'remoto.baixo_risco', 'medio': 'remoto.medio_risco', 'alto': 'remoto.alto_risco'}[self.risco]


CATALOGO = {a.chave: a for a in (
    Acao('inventario', 'Atualizar inventário agora', 'baixo',
         'Pede à máquina um inventário completo agora (hardware, programas, rede, impressoras). Não muda nada nela.',
         'arrow-repeat'),
    Acao('spooler', 'Reiniciar o serviço de impressão', 'baixo',
         'Para o spooler do Windows, apaga (se marcado) os documentos presos na fila e liga de novo. Resolve boa '
         'parte dos "não imprime". Quem estiver imprimindo agora perde o documento em andamento.', 'printer',
         texto_colaborador='O TI reiniciou o serviço de impressão do seu computador.'),
    Acao('dhcp_renovar', 'Renovar o IP (DHCP)', 'baixo',
         'Pede ao DHCP para renovar o endereço dos adaptadores em DHCP, sem soltar o atual antes: se o DHCP não '
         'responder, a máquina continua com o IP de hoje.', 'ethernet',
         texto_colaborador='O TI renovou a conexão de rede do seu computador.'),
    Acao('dns_limpar', 'Limpar o cache de DNS', 'baixo',
         'Esquece os endereços de sites guardados (ipconfig /flushdns). Ajuda quando um site ou sistema mudou de '
         'servidor e "só aqui não abre".', 'globe',
         texto_colaborador='O TI limpou o cache de internet (DNS) do seu computador.'),
    Acao('gpupdate', 'Reaplicar as políticas (gpupdate)', 'baixo',
         'Reaplica as políticas do Windows (gpupdate /force). Não reinicia e não desconecta ninguém.', 'shield-check',
         texto_colaborador='O TI reaplicou as configurações do Windows no seu computador.'),
    Acao('mensagem', 'Mensagem na tela', 'baixo',
         f'Mostra um aviso na tela de quem estiver usando a máquina (só texto, até {LIMITE_MENSAGEM} caracteres). '
         'Ex.: "Vou reiniciar seu computador às 12h. Salve seus arquivos."', 'chat-square-text', visivel=True),
    Acao('diagnostico', 'Coletar pacote de diagnóstico', 'medio',
         'Junta configuração de rede, erros recentes do Windows, discos, impressoras e o log do agente num .zip que '
         'volta anexado à ação (e ao chamado). Não muda nada na máquina; o pacote tem nomes de máquina e de rede, '
         'por isso só o TI vê.', 'file-earmark-zip',
         texto_colaborador='O TI coletou informações técnicas do seu computador para analisar o problema.'),
    Acao('reiniciar', 'Reiniciar com aviso', 'alto',
         'Avisa quem está na máquina, que pode adiar algumas vezes; depois reinicia com a contagem regressiva do '
         'Windows. Pode ser agendado (ex.: no almoço). Quem não salvou o trabalho perde o que não salvou.',
         'bootstrap-reboot', visivel=True, texto_colaborador='O TI reiniciou o seu computador.'),
    Acao('rede_ip', 'Alterar IP / DNS / gateway', 'alto',
         'Troca a configuração de rede de UM adaptador (IP fixo ou DHCP). A máquina testa conflito antes, guarda a '
         'configuração atual e VOLTA SOZINHA se não falar com o HelpDesk pelo IP novo dentro do prazo.',
         'diagram-2', reautenticar=True, prazo_h=0.5,
         texto_colaborador='O TI ajustou a configuração de rede do seu computador.'),
    Acao('desinstalar', 'Desinstalar o agente', 'alto',
         'Remove o agente desta máquina (serviço, programa, chave e dados) e revoga o dispositivo aqui. Para voltar, '
         'só reinstalando com um código novo.', 'trash3', reautenticar=True, prazo_h=0.5),
)}
ORDEM = list(CATALOGO)


class Erro(Exception):
    """Pedido inválido ou proibido: a mensagem vai para a tela."""


class Proibido(Erro):
    """Sem permissão para esta ação (403)."""


class PrecisaReautenticar(Erro):
    """Ação de alto risco sem reautenticação recente."""


# ---------------------------------------------------------------- política

def politica(conn):
    return configuracoes.obter(conn, 'acoes')


def ligada(pol, chave):
    return chave in CATALOGO and chave not in (pol.get('desligadas') or ())


def disponiveis(usuario, pol):
    """Ações que esta pessoa pode pedir (papel + política), na ordem do catálogo."""
    return [CATALOGO[k] for k in ORDEM if ligada(pol, k) and pode(usuario, CATALOGO[k].permissao)]


def _redes(textos):
    saida = []
    for t in textos or ():
        try:
            saida.append(ipaddress.ip_network(str(t).strip(), strict=False))
        except ValueError:
            continue
    return [r for r in saida if r.version == 4]


def _ip4(texto, nome):
    try:
        ip = ipaddress.IPv4Address(str(texto or '').strip())
    except ValueError:
        raise Erro(f'{nome}: "{str(texto or "")[:40]}" não é um endereço IPv4 válido (ex.: 198.51.100.70).') from None
    return ip


def salvar_politica(conn, ator, form):
    """Ações ligadas, sub-redes, reservados, DHCP e prazo (a chave geral tem função própria). `form`: MultiDict."""
    atual = politica(conn)
    desligadas = sorted(k for k in CATALOGO if form.get(f'acao_{k}') != '1')
    sub_redes = []
    for linha in re.split(r'[\s,;]+', form.get('sub_redes') or ''):
        if not linha:
            continue
        try:
            rede = ipaddress.ip_network(linha, strict=False)
        except ValueError:
            raise Erro(f'Sub-rede "{linha[:40]}" inválida. Use o formato 198.51.100.0/24.') from None
        if rede.version != 4 or rede.prefixlen < 16 or rede.prefixlen > 30 or not rede.is_private:
            raise Erro(f'Sub-rede {rede}: use uma rede privada IPv4 entre /16 e /30.')
        sub_redes.append(str(rede))
    reservados = [str(_ip4(t, 'IP reservado')) for t in re.split(r'[\s,;]+', form.get('reservados') or '') if t]
    ini, fim = (form.get('dhcp_inicio') or '').strip(), (form.get('dhcp_fim') or '').strip()
    if bool(ini) != bool(fim):
        raise Erro('Faixa do DHCP: preencha o início e o fim (ou deixe os dois vazios).')
    if ini:
        a, b = _ip4(ini, 'Início do DHCP'), _ip4(fim, 'Fim do DHCP')
        if a > b:
            raise Erro('Faixa do DHCP: o início vem antes do fim.')
        ini, fim = str(a), str(b)
    try:
        prazo = int(str(form.get('prazo_rede_s') or '90').strip())
    except ValueError:
        raise Erro('Prazo para confirmar o IP novo: informe os segundos.') from None
    if not 30 <= prazo <= 300:
        raise Erro('Prazo para confirmar o IP novo: use de 30 a 300 segundos.')
    valor = {**atual, 'desligadas': desligadas, 'sub_redes': sorted(set(sub_redes)),
             'reservados': sorted(set(reservados), key=ipaddress.IPv4Address), 'dhcp_inicio': ini, 'dhcp_fim': fim,
             'prazo_rede_s': prazo}
    configuracoes._salvar(conn, ator, 'acoes', valor, 'config.acoes')


def chave_geral(conn, ator, ligar):
    """Liga/desliga tudo. Desligar cancela o que ainda não foi entregue (e o agente passa a recusar qualquer ação)."""
    pol = politica(conn)
    if bool(pol.get('ligado')) == bool(ligar):
        return 0
    configuracoes._salvar(conn, ator, 'acoes', {**pol, 'ligado': bool(ligar)},
                          'acoes.chave_geral.ligar' if ligar else 'acoes.chave_geral.desligar')
    n = 0
    if not ligar:
        travar(conn)
        for a in repo.listar(conn, 'aguardando', limite=1000):
            if repo.marcar(conn, a['id'], 'cancelada', de=('aguardando',), cancelada_por=ator.usuario,
                           cancelada_em=agora(), terminada_em=agora(),
                           resultado='Cancelada: a chave geral das ações remotas foi desligada.'):
                n += 1
                auditar(conn, ator, 'acao.cancelar', 'acao_remota', a['id'], {'situacao': 'aguardando'},
                        {'situacao': 'cancelada', 'motivo': 'chave geral desligada'})
    return n


# ---------------------------------------------------------------- validação dos parâmetros (servidor)

def _texto_mensagem(texto):
    texto = str(texto or '').replace('\r\n', '\n').replace('\r', '\n')
    texto = ''.join(ch for ch in texto if ch == '\n' or (ch.isprintable() and ch not in '  '))
    linhas = [' '.join(linha.split()) for linha in texto.split('\n')]
    texto = '\n'.join(linhas).strip()
    texto = re.sub(r'\n{3,}', '\n\n', texto)
    if not texto:
        raise Erro('Escreva a mensagem que vai aparecer na tela.')
    if len(texto) > LIMITE_MENSAGEM:
        raise Erro(f'Mensagem com {len(texto)} caracteres: o limite é {LIMITE_MENSAGEM}.')
    if texto.count('\n') > 8:
        raise Erro('Mensagem com linhas demais (máximo 9).')
    return texto


def _inteiro(valor, padrao, minimo, maximo, nome):
    if valor in (None, ''):
        return padrao
    try:
        n = int(str(valor).strip())
    except ValueError:
        raise Erro(f'{nome}: informe um número.') from None
    if not minimo <= n <= maximo:
        raise Erro(f'{nome}: use de {minimo} a {maximo}.')
    return n


def _agendamento(texto):
    """datetime-local da tela (horário daqui) -> texto UTC do banco, ou None."""
    texto = (texto or '').strip()
    if not texto:
        return None
    try:
        local = datetime.fromisoformat(texto)
    except ValueError:
        raise Erro('Agendar para: data e hora inválidas.') from None
    quando = (local if local.tzinfo else local.astimezone()).astimezone(UTC)
    agora_dt = datetime.now(UTC)
    if quando < agora_dt - timedelta(minutes=1):
        raise Erro('Agendar para: escolha um horário no futuro (ou deixe vazio para agora).')
    if quando > agora_dt + timedelta(days=7):
        raise Erro('Agendar para: no máximo 7 dias à frente.')
    return quando.strftime(FORMATO)


def adaptadores(disp):
    """Adaptadores do último inventário (para o formulário de rede): só IPv4, com MAC."""
    inv = json.loads(disp['inventario']) if disp['inventario'] else {}
    saida = []
    for a in inv.get('rede') or ():
        mac = (a.get('mac') or '').upper().replace('-', ':')
        if not RE_MAC.fullmatch(mac):
            continue
        ips = [ip for ip in a.get('ips') or () if ':' not in ip]
        mascara = next((m for m in a.get('mascaras') or () if '.' in m), None)
        prefixo = None
        if mascara:
            try:
                prefixo = ipaddress.IPv4Network(f'0.0.0.0/{mascara}').prefixlen
            except ValueError:
                prefixo = None
        if _virtual(a, prefixo):
            continue
        saida.append({'mac': mac, 'nome': a.get('nome') or a.get('descricao') or mac, 'descricao': a.get('descricao'),
                      'ip': ips[0] if ips else None, 'prefixo': prefixo, 'mascara': mascara,
                      'gateway': next((g for g in a.get('gateway') or () if ':' not in g), None),
                      'dns': [d for d in a.get('dns') or () if ':' not in d][:2], 'dhcp': a.get('dhcp'),
                      'tipo': a.get('tipo')})
    return saida


def _virtual(a, prefixo):
    """Adaptador que não é placa de rede de verdade (ex.: "Topaz Loopback" de software de banco, /32): fora da lista
    para ninguém trocar o IP dele por engano."""
    nome = f'{a.get("nome") or ""} {a.get("descricao") or ""}'.lower()
    return prefixo == 32 or any(p in nome for p in ('loopback', 'virtual', 'vpn', 'tap-', 'wan miniport'))


def _atualizar_rede_no_inventario(conn, disp, p, novo):
    """Depois da troca confirmada, a rede do adaptador no inventário guardado já mostra o que vale agora (o inventário
    completo só volta em até 4 h; sem isto as telas e o próximo formulário usariam o IP antigo)."""
    atual = repo_agente.dispositivo(conn, disp['id'])
    if not atual or not atual['inventario']:
        return
    inv = json.loads(atual['inventario'])
    mac = p['mac'].upper().replace('-', ':')
    for a in inv.get('rede') or ():
        if (a.get('mac') or '').upper().replace('-', ':') != mac:
            continue
        a['ips'] = [novo] + [ip for ip in a.get('ips') or () if ':' in ip]  # mantém o IPv6
        a['dhcp'] = p['modo'] == 'dhcp'
        if p['modo'] == 'fixo':
            a['mascaras'] = [str(ipaddress.IPv4Network(f'0.0.0.0/{p["prefixo"]}').netmask)]
            a['gateway'], a['dns'] = [p['gateway']], list(p['dns'])
    conn.execute('UPDATE dispositivos SET inventario = ? WHERE id = ?', (json.dumps(inv, ensure_ascii=False), disp['id']))


def _prefixo(texto):
    texto = str(texto or '').strip().lstrip('/')
    if not texto:
        raise Erro('Informe a máscara (ex.: 255.255.255.0 ou /24).')
    try:
        if '.' in texto:
            return ipaddress.IPv4Network(f'0.0.0.0/{texto}').prefixlen
        n = int(texto)
    except ValueError:
        raise Erro(f'Máscara "{texto[:20]}" inválida (ex.: 255.255.255.0 ou /24).') from None
    if not 8 <= n <= 30:
        raise Erro('Máscara: use de /8 a /30.')
    return n


def validar_rede(conn, disp, form, pol):
    """Formulário de rede -> parâmetros. Valida formato, sub-rede permitida, reservados, faixa do DHCP e conflito com
    outro equipamento/máquina. -> (parametros, aviso_dhcp_reserva)"""
    lista = {a['mac']: a for a in adaptadores(disp)}
    mac = (form.get('mac') or '').upper().replace('-', ':')
    if mac not in lista:
        raise Erro('Escolha um adaptador da lista (ela vem do último inventário da máquina).')
    adaptador = lista[mac]
    modo = form.get('modo')
    prazo = int(pol.get('prazo_rede_s') or 90)
    base = {'mac': mac, 'adaptador': (adaptador['nome'] or '')[:80], 'modo': modo, 'prazo_s': prazo,
            'ip_anterior': adaptador['ip']}
    if modo == 'dhcp':
        if adaptador['dhcp']:
            raise Erro('Esse adaptador já está em DHCP: nada a mudar.')
        return {**base, 'ip': None, 'prefixo': None, 'gateway': None, 'dns': []}
    if modo != 'fixo':
        raise Erro('Escolha o modo: IP fixo ou DHCP.')
    redes_ok = _redes(pol.get('sub_redes'))
    if not redes_ok:
        raise Erro('Nenhuma sub-rede liberada para IP fixo. Cadastre em Admin › Ações remotas (ex.: 198.51.100.0/24).')
    ip = _ip4(form.get('ip'), 'IP')
    prefixo = _prefixo(form.get('mascara'))
    rede = ipaddress.IPv4Network(f'{ip}/{prefixo}', strict=False)
    permitida = next((r for r in redes_ok if rede.subnet_of(r)), None)
    if permitida is None:
        raise Erro(f'{ip}/{prefixo} está fora das sub-redes liberadas ({", ".join(map(str, redes_ok))}).')
    if ip in (rede.network_address, rede.broadcast_address):
        raise Erro(f'{ip} é o endereço da rede ou de broadcast de {rede}: escolha outro.')
    gateway = _ip4(form.get('gateway'), 'Gateway')
    if gateway not in rede or gateway in (rede.network_address, rede.broadcast_address):
        raise Erro(f'O gateway {gateway} precisa estar dentro de {rede}.')
    if gateway == ip:
        raise Erro('O IP da máquina não pode ser o mesmo do gateway.')
    reservados = {ipaddress.IPv4Address(r) for r in pol.get('reservados') or ()}
    if ip in reservados:
        raise Erro(f'{ip} está na lista de IPs reservados (Admin › Ações remotas).')
    if pol.get('dhcp_inicio') and pol.get('dhcp_fim'):
        ini, fim = ipaddress.IPv4Address(pol['dhcp_inicio']), ipaddress.IPv4Address(pol['dhcp_fim'])
        if ini <= ip <= fim:
            raise Erro(f'{ip} está dentro da faixa do DHCP ({ini} a {fim}): o DHCP pode entregá-lo a outra máquina. '
                       'Escolha um IP fora da faixa.')
    dns = []
    for t in (form.get('dns1'), form.get('dns2')):
        if (t or '').strip():
            dns.append(str(_ip4(t, 'DNS')))
    if not dns:
        raise Erro('Informe pelo menos um DNS (normalmente o gateway ou o servidor da rede).')
    usados = repo.ips_em_uso(conn, exceto_dispositivo=disp['id'], exceto_equipamento=disp['equipamento_codigo'])
    if str(ip) in usados:
        raise Erro(f'{ip} já é usado por {usados[str(ip)]}. Escolha outro IP.')
    if adaptador['ip'] == str(ip) and not adaptador['dhcp'] and adaptador['gateway'] == str(gateway) \
            and adaptador['prefixo'] == prefixo and adaptador['dns'] == dns:
        raise Erro('A configuração pedida é igual à atual: nada a mudar.')
    return {**base, 'ip': str(ip), 'prefixo': prefixo, 'gateway': str(gateway), 'dns': dns}


def parametros(conn, acao, disp, form, pol):
    """Formulário -> parâmetros validados (o agente valida de novo). -> (parametros, agendada_para)"""
    if acao == 'spooler':
        return {'limpar_fila': form.get('limpar_fila') == '1'}, None
    if acao == 'mensagem':
        return {'texto': _texto_mensagem(form.get('texto'))}, None
    if acao == 'reiniciar':
        return {'aviso_min': _inteiro(form.get('aviso_min'), 5, 1, 60, 'Aviso antes de reiniciar (min)'),
                'adiamentos': _inteiro(form.get('adiamentos'), 2, 0, 3, 'Quantas vezes pode adiar'),
                'adiar_min': _inteiro(form.get('adiar_min'), 60, 15, 240, 'Adiar por (min)')}, \
            _agendamento(form.get('agendar_para'))
    if acao == 'rede_ip':
        return validar_rede(conn, disp, form, pol), None
    return {}, None


def _rotulo(disp, eq=None):
    if eq:
        return f'{eq["codigo"]} · {eq["nome"]}'
    return disp['equipamento_codigo'] or disp['hostname']


def resumo(acao, params, disp, eq=None, agendada_para=None):
    """Prévia em uma linha: 'TI-0042 · PC Faturamento · Ethernet: 198.51.100.61 → 198.51.100.70/24 (fixo)'."""
    alvo = _rotulo(disp, eq)
    a = CATALOGO[acao]
    if acao == 'rede_ip':
        de = params.get('ip_anterior') or '?'
        if params['modo'] == 'dhcp':
            return f'{alvo} · {params["adaptador"]}: {de} → DHCP (automático)'
        return (f'{alvo} · {params["adaptador"]}: {de} → {params["ip"]}/{params["prefixo"]} (fixo), gateway '
                f'{params["gateway"]}, DNS {", ".join(params["dns"])}')
    if acao == 'spooler':
        return f'{alvo} · {a.nome}' + (' e limpar a fila' if params.get('limpar_fila') else '')
    if acao == 'mensagem':
        texto = params['texto'].replace('\n', ' ')
        return f'{alvo} · Mensagem: "{texto[:80]}{"…" if len(texto) > 80 else ""}"'
    if acao == 'reiniciar':
        quando = ''
        if agendada_para:
            dt = ler_data(agendada_para).astimezone()
            quando = f' às {dt:%H:%M} de {dt:%d/%m}'
        return f'{alvo} · Reiniciar{quando} (aviso de {params["aviso_min"]} min, pode adiar {params["adiamentos"]}x)'
    return f'{alvo} · {a.nome}'


# ---------------------------------------------------------------- pedir e cancelar (telas do TI)

def checar_permissao(usuario, acao, reautenticado, https, cfg):
    a = CATALOGO.get(acao)
    if a is None:
        raise Erro('Ação desconhecida.')
    if not pode(usuario, a.permissao):
        raise Proibido('Seu perfil não pode pedir esta ação.')
    if cfg.acoes_exigem_https and not https:
        raise Erro('Ações remotas só pelo endereço seguro (https). Abra o HelpDesk pelo https e repita.')
    if a.reautenticar and not reautenticado:
        raise PrecisaReautenticar('Confirme sua senha e o código do app autenticador.')
    return a


def _preparar(conn, usuario, dispositivo_id, acao, form, cfg, reautenticado, https):
    """Tudo o que vale para pedir (permissão, política, máquina, motivo, chamado, parâmetros) sem gravar nada."""
    a = checar_permissao(usuario, acao, reautenticado, https, cfg)
    if cfg.agente_modo == 'desligado':
        raise Erro('O agente está desligado neste servidor (AGENTE_MODO=desligado).')
    pol = politica(conn)
    if not pol.get('ligado'):
        raise Erro('A chave geral das ações remotas está desligada (Admin › Ações remotas).')
    if not ligada(pol, acao):
        raise Erro(f'"{a.nome}" está desligada na política (Admin › Ações remotas).')
    disp = repo_agente.dispositivo(conn, dispositivo_id)
    if disp is None or disp['revogado_em']:
        raise Erro('Máquina não encontrada ou revogada.')
    motivo = ' '.join((form.get('motivo') or '').split())[:300]
    if len(motivo) < 5:
        raise Erro('Escreva o motivo (pelo menos 5 caracteres): ele fica na auditoria.')
    chamado_id = None
    if (form.get('chamado') or '').strip():
        try:
            chamado_id = int(str(form.get('chamado')).strip().lstrip('#'))
        except ValueError:
            raise Erro('Chamado: informe o número (ex.: 123).') from None
        if repo_chamados.obter(conn, chamado_id) is None:
            raise Erro(f'Chamado #{chamado_id} não existe.')
    if acao == 'rede_ip':
        andamento = repo.rede_em_andamento(conn)
        if andamento:
            raise Erro(f'Já existe uma alteração de rede em andamento (ação #{andamento["id"]}). Uma máquina por vez.')
    params, agendada = parametros(conn, acao, disp, form, pol)
    eq = repo_eq.obter(conn, disp['equipamento_codigo']) if disp['equipamento_codigo'] else None
    return {'acao': a, 'disp': disp, 'eq': eq, 'motivo': motivo, 'chamado_id': chamado_id, 'parametros': params,
            'agendada_para': agendada, 'resumo': resumo(acao, params, disp, eq, agendada),
            'simulacao': cfg.agente_modo != 'real'}


def previa(conn, usuario, dispositivo_id, acao, form, cfg, reautenticado=False, https=False):
    """Para a tela de confirmação: o mesmo que pedir valida, sem gravar."""
    return _preparar(conn, usuario, dispositivo_id, acao, form, cfg, reautenticado, https)


def pedir(conn, ator, usuario, dispositivo_id, acao, form, cfg, reautenticado=False, https=False):
    """Cria a ação na fila. -> id. Tudo o que pode dar errado vira Erro com mensagem para a tela."""
    travar(conn)
    p = _preparar(conn, usuario, dispositivo_id, acao, form, cfg, reautenticado, https)
    a, disp, agendada = p['acao'], p['disp'], p['agendada_para']
    base = ler_data(agendada) if agendada else datetime.now(UTC)
    expira = (base + timedelta(hours=a.prazo_h if not agendada else 2)).strftime(FORMATO)
    try:
        acao_id = repo.inserir(conn, secrets.token_hex(16), disp['id'], acao, a.risco, p['parametros'], p['resumo'],
                               p['motivo'], p['chamado_id'], p['simulacao'], ator.usuario, reautenticado, agendada,
                               expira)
    except sqlite3.IntegrityError:  # índice "uma alteração de rede por vez" (corrida entre duas telas)
        raise Erro('Já existe uma alteração de rede em andamento. Uma máquina por vez.') from None
    auditar(conn, ator, 'acao.pedir', 'acao_remota', acao_id, None,
            {'acao': acao, 'risco': a.risco, 'dispositivo': disp['id'], 'resumo': p['resumo'], 'motivo': p['motivo'],
             'chamado': p['chamado_id'], 'parametros': p['parametros'], 'simulacao': p['simulacao'],
             'agendada_para': agendada, 'reautenticado': bool(reautenticado)})
    log.info('Ação remota #%s pedida por %s: %s (%s)', acao_id, ator.usuario, acao, disp['hostname'])
    return acao_id


def pode_cancelar(usuario, acao):
    return acao['situacao'] == 'aguardando' and pode(usuario, CATALOGO[acao['acao']].permissao)


def cancelar(conn, ator, usuario, acao_id):
    travar(conn)
    a = repo.obter(conn, acao_id)
    if a is None:
        raise Erro('Ação não encontrada.')
    if not pode(usuario, CATALOGO[a['acao']].permissao):
        raise Proibido('Seu perfil não pode cancelar esta ação.')
    if not repo.marcar(conn, acao_id, 'cancelada', de=('aguardando',), cancelada_por=ator.usuario,
                       cancelada_em=agora(), terminada_em=agora(), resultado=f'Cancelada por {ator.nome or ator.usuario}'):
        raise Erro('Só dá para cancelar enquanto a ação não foi entregue à máquina.')
    auditar(conn, ator, 'acao.cancelar', 'acao_remota', acao_id, {'situacao': a['situacao']}, {'situacao': 'cancelada'})


# ---------------------------------------------------------------- entrega ao agente

def _agora_s():
    return int(datetime.now(UTC).timestamp())


def montar_comando(acao, agora_s=None):
    agora_s = agora_s if agora_s is not None else _agora_s()
    return {'v': 1, 'id': acao['comando_id'], 'dispositivo': acao['dispositivo_id'], 'acao': acao['acao'],
            'parametros': acao['parametros'], 'simulacao': bool(acao['simulacao']), 'emitido': agora_s,
            'expira': agora_s + VALIDADE_COMANDO_S}


def assinar_comando(privada, comando):
    return {'comando': comando, 'assinatura': ass.assinar(privada, ass.texto_comando(comando))}


def ligadas_para(conn, cfg):
    return cfg.agente_modo != 'desligado' and bool(politica(conn).get('ligado'))


def pendentes(conn, disp, cfg):
    return ligadas_para(conn, cfg) and repo.tem_para_entregar(conn, disp['id'], agora())


def entregar(conn, disp, cfg, privada, ip=None):
    """GET /comandos: o que está na fila desta máquina, cada um assinado agora (validade de 10 min)."""
    if not ligadas_para(conn, cfg):
        return []
    travar(conn)
    pol = politica(conn)
    saida = []
    for a in repo.para_entregar(conn, disp['id'], agora()):
        if not ligada(pol, a['acao']):  # desligada na política depois do pedido: não vai mais
            if repo.marcar(conn, a['id'], 'cancelada', de=('aguardando',), cancelada_por='política',
                           cancelada_em=agora(), terminada_em=agora(),
                           resultado='Cancelada: a ação foi desligada na política antes da entrega.'):
                auditar(conn, SISTEMA, 'acao.cancelar', 'acao_remota', a['id'], {'situacao': 'aguardando'},
                        {'situacao': 'cancelada', 'motivo': 'desligada na política'})
            continue
        if not repo.entregar(conn, a['id']):
            continue
        if cfg.agente_modo != 'real':  # servidor voltou para simulação depois do pedido: vale o modo de agora
            a = {**a, 'simulacao': 1}
        comando = montar_comando(a)
        saida.append(assinar_comando(privada, comando))
        auditar(conn, Ator('agente', 'agente', ip, disp['hostname']), 'acao.entregar', 'acao_remota', a['id'],
                {'situacao': 'aguardando'}, {'situacao': 'entregue', 'valido_ate': comando['expira']})
    return saida


# ---------------------------------------------------------------- resultado vindo do agente

class ErroAgente(Exception):
    def __init__(self, status, codigo, mensagem):
        super().__init__(mensagem)
        self.status, self.codigo, self.mensagem = status, codigo, mensagem


def _corta(valor, limite):
    if valor is None:
        return None
    texto = str(valor)
    texto = ''.join(ch for ch in texto if ch in '\n\t' or ch.isprintable())
    return texto[:limite] + ('…' if len(texto) > limite else '')


def _salvar_diagnostico(pasta_uploads, comando_id, b64):
    try:
        dados = base64.b64decode(b64 or '', validate=True)
    except (ValueError, binascii.Error):
        raise ErroAgente(400, 'diagnostico', 'Pacote de diagnóstico não é base64.') from None
    if not dados or len(dados) > LIMITE_DIAGNOSTICO:
        raise ErroAgente(413, 'diagnostico', 'Pacote de diagnóstico vazio ou grande demais.')
    try:
        with zipfile.ZipFile(io.BytesIO(dados)) as zf:
            nomes = zf.namelist()
            if set(nomes) - NOMES_DIAGNOSTICO or len(nomes) != len(set(nomes)):
                raise ErroAgente(400, 'diagnostico', 'Pacote de diagnóstico com arquivos inesperados.')
            if sum(i.file_size for i in zf.infolist()) > 10 * 1024 * 1024:
                raise ErroAgente(400, 'diagnostico', 'Pacote de diagnóstico grande demais.')
    except zipfile.BadZipFile:
        raise ErroAgente(400, 'diagnostico', 'Pacote de diagnóstico não é um .zip.') from None
    pasta = os.path.join(pasta_uploads, 'diagnosticos')
    os.makedirs(pasta, exist_ok=True)
    nome = f'diagnostico-{comando_id}.zip'
    with open(os.path.join(pasta, nome), 'wb') as f:
        f.write(dados)
    return {'arquivo': nome, 'tamanho': len(dados), 'itens': len(nomes)}


def caminho_diagnostico(pasta_uploads, acao):
    nome = (acao.get('dados') or {}).get('arquivo')
    if not nome or nome != f'diagnostico-{acao["comando_id"]}.zip':
        return None
    caminho = os.path.join(pasta_uploads, 'diagnosticos', nome)
    return caminho if os.path.isfile(caminho) else None


TRANSICOES = {
    'executando': ('entregue',),
    'adiada': ('executando', 'entregue'),
    'aplicado': ('executando', 'entregue'),
    'concluida': ('entregue', 'executando', 'expirada'),
    'falhou': ('entregue', 'executando', 'expirada'),
    'recusada': ('entregue', 'executando', 'expirada'),
    'revertida': ('entregue', 'executando', 'expirada', 'concluida'),  # concluída: o agente caiu logo depois
}


def receber_estado(conn, disp, comando_id, dados, ip, cfg):
    """POST /comandos/<id>/estado. -> dict da resposta ao agente ({'ok': True} ou {'confirmado': True})."""
    if not RE_COMANDO.fullmatch(comando_id or ''):
        raise ErroAgente(404, 'comando', 'Comando desconhecido.')
    travar(conn)
    a = repo.por_comando(conn, comando_id, disp['id'])
    if a is None:
        raise ErroAgente(404, 'comando', 'Comando desconhecido.')
    situacao = dados.get('situacao')
    if situacao not in TRANSICOES:
        raise ErroAgente(400, 'situacao', 'Situação inválida.')
    if situacao == 'aplicado' and a['situacao'] == 'concluida' and a['acao'] == 'rede_ip' \
            and (a['dados'] or {}).get('ip') == (ip or '') and not a['simulacao']:
        return {'ok': True, 'confirmado': True, 'repetido': True}  # resposta da confirmação se perdeu
    if a['situacao'] not in TRANSICOES[situacao]:
        if a['situacao'] == situacao or (situacao == 'concluida' and a['situacao'] == 'concluida'):
            return {'ok': True, 'repetido': True}  # o agente repetiu o envio (resposta perdida): nada muda
        raise ErroAgente(409, 'situacao', f'A ação está "{a["situacao"]}": não aceita "{situacao}".')
    ator = Ator('agente', 'agente', ip, disp['hostname'])
    resultado = _corta(dados.get('resultado'), LIMITE_RESULTADO)
    saida = _corta(dados.get('saida'), LIMITE_SAIDA)
    simulado = bool(dados.get('simulado'))
    if situacao == 'executando':
        repo.marcar(conn, a['id'], 'executando', de=('entregue',), iniciada_em=agora(),
                    resultado=resultado or 'Executando na máquina…')
        auditar(conn, ator, 'acao.executando', 'acao_remota', a['id'], {'situacao': a['situacao']},
                {'situacao': 'executando'})
        return {'ok': True}
    if situacao == 'adiada':
        repo.marcar(conn, a['id'], 'executando', de=('executando', 'entregue'),
                    iniciada_em=a['iniciada_em'] or agora(), resultado=resultado or 'Adiado por quem usa a máquina.')
        auditar(conn, ator, 'acao.adiada', 'acao_remota', a['id'], None, {'resultado': resultado})
        return {'ok': True}
    if situacao == 'aplicado':
        return _confirmar_rede(conn, a, disp, dados, ip, ator)
    if a['acao'] == 'rede_ip' and situacao == 'concluida' and not a['simulacao'] and not simulado:
        raise ErroAgente(409, 'situacao', 'Alteração de rede só conclui pelo contato no IP novo.')
    if situacao == 'revertida' and a['acao'] != 'rede_ip':
        raise ErroAgente(400, 'situacao', 'Só a alteração de rede é revertida.')
    if situacao == 'revertida' and a['situacao'] == 'concluida':
        _desfazer_ip_no_inventario(conn, a, disp, ator)
    extra = {}
    if situacao == 'concluida' and a['acao'] == 'diagnostico' and not simulado:
        try:
            extra = _salvar_diagnostico(cfg.upload_folder, a['comando_id'], dados.get('pacote'))
        except ErroAgente as erro:  # pacote ruim: a ação termina como "falhou" (não fica "executando" por 24 h)
            situacao, resultado, saida = 'falhou', f'Pacote de diagnóstico recusado: {erro.mensagem}', None
    if simulado and not a['simulacao']:
        log.warning('Ação #%s: agente respondeu em simulação (modo local da máquina).', a['id'])
    _finalizar(conn, a, situacao, resultado, saida, {**extra, 'simulado': simulado}, ator)
    if situacao == 'concluida' and a['acao'] == 'desinstalar' and not simulado:
        from . import agente
        agente.revogar(conn, SISTEMA, disp['id'])
    return {'ok': True}


def _desfazer_ip_no_inventario(conn, a, disp, ator):
    """A troca tinha sido confirmada, mas o agente caiu antes de apagar o rede_pendente.json e voltou ao subir: o
    inventário volta para o IP anterior (a verdade é o que está na máquina)."""
    p, novo = a['parametros'], (a['dados'] or {}).get('ip')
    anterior = p.get('ip_anterior')
    repo_agente.inserir_mudanca(conn, disp['id'], 'ip_remoto', novo, anterior,
                                f'Troca de IP da ação #{a["id"]} desfeita pela máquina ao reiniciar: {novo} → '
                                f'{anterior or "—"}'[:300])
    if disp['equipamento_codigo'] and anterior:
        eq = repo_eq.obter(conn, disp['equipamento_codigo'])
        if eq is not None and eq['ip'] == novo:
            repo.atualizar_ip_equipamento(conn, eq['codigo'], anterior)
            auditar(conn, ator, 'equipamento.ip', 'equipamento', eq['codigo'], {'ip': novo}, {'ip': anterior})


def _finalizar(conn, a, situacao, resultado, saida, dados, ator):
    padrao = {'concluida': 'Concluída.', 'falhou': 'Falhou na máquina.', 'recusada': 'A máquina recusou o comando.',
              'revertida': 'Revertida: a máquina voltou à configuração anterior.'}[situacao]
    resultado = resultado or padrao
    if not repo.marcar(conn, a['id'], situacao, de=TRANSICOES[situacao], terminada_em=agora(), resultado=resultado,
                       saida=saida, dados=dados or None):
        return  # outra resposta mudou a ação no meio: não duplica auditoria nem nota
    auditar(conn, ator, 'acao.resultado', 'acao_remota', a['id'], {'situacao': a['situacao']},
            {'situacao': situacao, 'resultado': resultado, 'simulado': bool((dados or {}).get('simulado'))})
    _registrar_no_chamado(conn, a, situacao, resultado, bool((dados or {}).get('simulado')) or bool(a['simulacao']))


def _registrar_no_chamado(conn, a, situacao, resultado, simulado):
    """Nota interna com o resultado e, se deu certo e é algo que o colaborador deve saber, um evento em linguagem
    simples no histórico dele."""
    if not a['chamado_id']:
        return
    acao = CATALOGO[a['acao']]
    sim = ' [SIMULAÇÃO: nada foi feito na máquina]' if simulado else ''
    texto = (f'Ação remota #{a["id"]} · {acao.nome} · {SITUACOES[situacao].lower()}{sim}: {resultado}\n'
             f'{a["resumo"]}\nMotivo: {a["motivo"]} (pedida por {a["pedido_por"]})')
    if situacao == 'concluida' and a['acao'] == 'diagnostico' and not simulado:
        texto += '\nO pacote de diagnóstico está na página da ação (Dispositivos › Ações).'
    repo_msg.inserir(conn, a['chamado_id'], 'nota', texto[:2000], 'Ações remotas', 'sistema')
    if situacao == 'concluida' and acao.texto_colaborador and not simulado:
        repo_msg.inserir(conn, a['chamado_id'], 'evento', acao.texto_colaborador, 'TI', 'sistema')


def _confirmar_rede(conn, a, disp, dados, ip, ator):
    """A máquina falou pelo IP novo: concluída. Para IP fixo o pedido TEM de vir do IP pedido."""
    p = a['parametros']
    novo = p['ip'] if p['modo'] == 'fixo' else _corta(dados.get('ip'), 45)
    try:
        ipaddress.IPv4Address(novo or '')
    except ValueError:
        raise ErroAgente(400, 'ip', 'IP novo inválido.') from None
    if (ip or '') != novo:
        raise ErroAgente(409, 'ip', f'O contato veio de {ip}, não do IP novo {novo}.')
    if p['modo'] == 'dhcp':
        redes = _redes(politica(conn).get('sub_redes'))
        if redes and not any(ipaddress.IPv4Address(novo) in r for r in redes):
            log.warning('Ação #%s: DHCP entregou %s, fora das sub-redes cadastradas.', a['id'], novo)
    resultado = f'Aplicado: a máquina respondeu pelo IP novo {novo}.'
    _finalizar_rede(conn, a, disp, novo, resultado, ator)
    return {'ok': True, 'confirmado': True}


def _finalizar_rede(conn, a, disp, novo, resultado, ator):
    repo.marcar(conn, a['id'], 'concluida', de=('executando', 'entregue'), terminada_em=agora(),
                resultado=resultado, dados={'ip': novo})
    p = a['parametros']
    texto = (f'IP alterado pelo TI (ação #{a["id"]}): {p.get("ip_anterior") or "—"} → {novo}'
             f' ({"fixo" if p["modo"] == "fixo" else "DHCP"}, {p["adaptador"]})')
    repo_agente.inserir_mudanca(conn, disp['id'], 'ip_remoto', p.get('ip_anterior'), novo, texto[:300])
    conn.execute('UPDATE dispositivos SET ultimo_ip = ? WHERE id = ?', (novo, disp['id']))
    _atualizar_rede_no_inventario(conn, disp, p, novo)
    if disp['equipamento_codigo']:
        eq = repo_eq.obter(conn, disp['equipamento_codigo'])
        if eq is not None:
            repo.atualizar_ip_equipamento(conn, eq['codigo'], novo)
            auditar(conn, ator, 'equipamento.ip', 'equipamento', eq['codigo'], {'ip': eq['ip']}, {'ip': novo})
    auditar(conn, ator, 'acao.resultado', 'acao_remota', a['id'], {'situacao': 'executando'},
            {'situacao': 'concluida', 'resultado': resultado, 'ip': novo})
    _registrar_no_chamado(conn, a, 'concluida', resultado, False)


# ---------------------------------------------------------------- tarefa periódica

def expirar(conn, agora_dt=None):
    """Fora do prazo sem ser entregue: expirada. Entregue/executando sem notícia: expirada (sem resposta)."""
    agora_dt = agora_dt or datetime.now(UTC)
    agora_txt = agora_dt.strftime(FORMATO)
    n = 0
    for a in repo.vencidas(conn, agora_txt):
        if repo.marcar(conn, a['id'], 'expirada', de=('aguardando',), terminada_em=agora_txt,
                       resultado='Expirada: a máquina não ficou online dentro do prazo.'):
            n += 1
            auditar(conn, SISTEMA, 'acao.expirar', 'acao_remota', a['id'], {'situacao': 'aguardando'},
                    {'situacao': 'expirada'})
            _registrar_no_chamado(conn, a, 'expirada', 'a máquina não ficou online dentro do prazo.', False)
    prazo_rede = int(politica(conn).get('prazo_rede_s') or 90)
    limite_entregue = (agora_dt - timedelta(minutes=SEM_INICIO_MIN)).strftime(FORMATO)
    limite_rede = (agora_dt - timedelta(seconds=prazo_rede + 300)).strftime(FORMATO)
    limite_exec = (agora_dt - timedelta(hours=EXECUTANDO_MAX_H)).strftime(FORMATO)
    for a in repo.sem_resposta(conn, limite_entregue, limite_rede, limite_exec):
        motivo = ('Sem resposta: a máquina não confirmou pelo IP novo nem avisou que voltou. Verifique-a no local.'
                  if a['acao'] == 'rede_ip' else 'Sem resposta da máquina depois da entrega.')
        if repo.marcar(conn, a['id'], 'expirada', de=('entregue', 'executando'), terminada_em=agora_txt,
                       resultado=motivo):
            n += 1
            auditar(conn, SISTEMA, 'acao.expirar', 'acao_remota', a['id'], {'situacao': a['situacao']},
                    {'situacao': 'expirada', 'resultado': motivo})
            _registrar_no_chamado(conn, a, 'expirada', motivo, False)
    return n


# ---------------------------------------------------------------- telas

def preparar(a):
    a = dict(a)
    a['def'] = CATALOGO.get(a['acao'])
    a['nome'] = a['def'].nome if a['def'] else a['acao']
    a['situacao_txt'] = SITUACOES.get(a['situacao'], a['situacao'])
    if a['situacao'] == 'expirada' and a.get('entregue_em'):
        a['situacao_txt'] = 'Sem resposta'
    a['aberta'] = a['situacao'] in repo.ABERTAS
    return a


def situacao_classe(situacao):
    return {'concluida': 'st-ok', 'aguardando': 'st-neutro', 'entregue': 'st-info', 'executando': 'st-info',
            'cancelada': 'st-neutro'}.get(situacao, 'st-alerta')


def sugerir_reserva(eq):
    """Equipamento que não sai do lugar (tudo menos notebook): reserva no DHCP costuma ser melhor que IP fixo na
    máquina (o DHCP continua sendo o dono do endereço e não há conflito)."""
    return eq is None or eq['tipo'] != 'notebook'
