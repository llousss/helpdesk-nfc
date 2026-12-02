"""Ações remotas no agente (fase 06): confere o comando assinado e executa SÓ o que está no catálogo.

Antes de qualquer coisa, o comando precisa passar por TODAS as checagens (`verificar`):
1. assinatura da chave do SERVIDOR (a mesma que assina as respostas; pública no agente.json);
2. é para ESTA máquina (id do dispositivo);
3. dentro da validade (emitido/expira, com folga de relógio) e validade curta (no máximo 15 min);
4. id nunca visto (cada id roda uma vez só; a lista fica no estado.json até o comando vencer);
5. ação no catálogo DESTE executável e parâmetros válidos (tipos, tamanhos, IPs reescritos pelo ipaddress);
6. chave geral do servidor ligada (vem em cada resposta assinada) e ações não desligadas no agente.json local.

Simulação (AGENTE_MODO=simulacao no servidor, ou "modo": "simulacao" no agente.json): confere tudo, registra o que
faria e responde "concluída (simulação)" sem tocar na máquina.

Troca de IP ("confirme ou volta"): guarda a configuração atual em rede_pendente.json, aplica a nova e tenta falar
com o HelpDesk SAINDO pelo IP novo até o prazo. Sem confirmação, volta sozinho para a anterior. Se o agente cair no
meio, ao subir de novo ele encontra o rede_pendente.json e volta (`recuperar_rede`).
"""
import base64
import ipaddress
import logging
import os
import re
import time

from . import protocolo
from .config import gravar_json, ler_json

log = logging.getLogger(__name__)

CATALOGO = ('inventario', 'spooler', 'dhcp_renovar', 'dns_limpar', 'gpupdate', 'mensagem', 'diagnostico', 'reiniciar',
            'rede_ip', 'desinstalar')
FOLGA_RELOGIO = 300
VALIDADE_MAX = 15 * 60
LIMITE_MENSAGEM = 300
LIMITE_PACOTE = 3 * 1024 * 1024  # igual ao servidor (LIMITE_DIAGNOSTICO)
RE_ID = re.compile(r'^[a-f0-9]{32}$')
RE_MAC = re.compile(r'^[0-9A-F]{2}(:[0-9A-F]{2}){5}$')
NOMES = {'inventario': 'Atualizar inventário', 'spooler': 'Reiniciar o serviço de impressão',
         'dhcp_renovar': 'Renovar o IP (DHCP)', 'dns_limpar': 'Limpar o cache de DNS', 'gpupdate': 'gpupdate',
         'mensagem': 'Mensagem na tela', 'diagnostico': 'Pacote de diagnóstico', 'reiniciar': 'Reiniciar',
         'rede_ip': 'Alterar IP', 'desinstalar': 'Desinstalar o agente'}


class Recusado(Exception):
    """Comando recusado antes de rodar (assinatura, validade, repetido, fora do catálogo, parâmetro ruim...)."""


# ---------------------------------------------------------------- parâmetros

def _ip(valor, nome):
    try:
        return str(ipaddress.IPv4Address(str(valor)))
    except (ValueError, TypeError):
        raise Recusado(f'{nome} inválido.') from None


def _int(valor, minimo, maximo, nome):
    if isinstance(valor, bool) or not isinstance(valor, int) or not minimo <= valor <= maximo:
        raise Recusado(f'{nome} fora da faixa.')
    return valor


def _so(p, chaves):
    extras = set(p) - set(chaves)
    if extras:
        raise Recusado(f'Parâmetros desconhecidos: {", ".join(sorted(extras))[:80]}.')


def validar(acao, p):
    """Parâmetros do comando -> dict limpo. Igual ao servidor, mas sem confiar nele."""
    if acao not in CATALOGO:
        raise Recusado(f'Ação fora do catálogo deste agente: {str(acao)[:40]!r}.')
    if not isinstance(p, dict):
        raise Recusado('Parâmetros não são um objeto.')
    if acao in ('inventario', 'dhcp_renovar', 'dns_limpar', 'gpupdate', 'diagnostico', 'desinstalar'):
        _so(p, ())
        return {}
    if acao == 'spooler':
        _so(p, ('limpar_fila',))
        if not isinstance(p.get('limpar_fila', False), bool):
            raise Recusado('limpar_fila inválido.')
        return {'limpar_fila': bool(p.get('limpar_fila'))}
    if acao == 'mensagem':
        _so(p, ('texto',))
        texto = p.get('texto')
        if not isinstance(texto, str) or not texto.strip() or len(texto) > LIMITE_MENSAGEM:
            raise Recusado('Mensagem vazia ou longa demais.')
        texto = ''.join(ch for ch in texto if ch == '\n' or ch.isprintable())
        return {'texto': texto}
    if acao == 'reiniciar':
        _so(p, ('aviso_min', 'adiamentos', 'adiar_min'))
        return {'aviso_min': _int(p.get('aviso_min'), 1, 60, 'aviso_min'),
                'adiamentos': _int(p.get('adiamentos'), 0, 3, 'adiamentos'),
                'adiar_min': _int(p.get('adiar_min'), 15, 240, 'adiar_min')}
    # rede_ip
    _so(p, ('mac', 'adaptador', 'modo', 'prazo_s', 'ip_anterior', 'ip', 'prefixo', 'gateway', 'dns'))
    mac = str(p.get('mac') or '').upper()
    if not RE_MAC.fullmatch(mac):
        raise Recusado('MAC inválido.')
    saida = {'mac': mac, 'adaptador': str(p.get('adaptador') or '')[:80], 'modo': p.get('modo'),
             'prazo_s': _int(p.get('prazo_s'), 30, 300, 'prazo_s')}
    if saida['modo'] == 'dhcp':
        return {**saida, 'ip': None, 'prefixo': None, 'gateway': None, 'dns': []}
    if saida['modo'] != 'fixo':
        raise Recusado('Modo de rede inválido.')
    ip, gw = _ip(p.get('ip'), 'IP'), _ip(p.get('gateway'), 'Gateway')
    prefixo = _int(p.get('prefixo'), 8, 30, 'Prefixo')
    dns = p.get('dns')
    if not isinstance(dns, list) or not 1 <= len(dns) <= 2:
        raise Recusado('DNS inválido.')
    rede = ipaddress.IPv4Network(f'{ip}/{prefixo}', strict=False)
    if ipaddress.IPv4Address(gw) not in rede or ip == gw or ipaddress.IPv4Address(ip) in (rede.network_address,
                                                                                          rede.broadcast_address):
        raise Recusado('IP/gateway incoerentes com a máscara.')
    if not ipaddress.IPv4Address(ip).is_private:
        raise Recusado('Só IPs de rede privada.')
    dns = [_ip(d, 'DNS') for d in dns]
    if not all(ipaddress.IPv4Address(d).is_private for d in dns):
        raise Recusado('Só DNS de rede privada.')
    return {**saida, 'ip': ip, 'prefixo': prefixo, 'gateway': gw, 'dns': dns}


# ---------------------------------------------------------------- verificação do comando assinado

def verificar(envelope, chave_servidor, meu_id, usados, agora=None):
    """-> comando (dict) pronto para rodar. Levanta Recusado com o motivo. Não marca como usado (quem chama marca
    ANTES de executar)."""
    agora = time.time() if agora is None else agora
    if not isinstance(envelope, dict) or not isinstance(envelope.get('comando'), dict):
        raise Recusado('Comando malformado.')
    c = envelope['comando']
    if not protocolo.confere(chave_servidor, protocolo.texto_comando(c), envelope.get('assinatura') or ''):
        raise Recusado('Assinatura do servidor inválida.')
    if c.get('v') != 1 or not RE_ID.fullmatch(str(c.get('id') or '')):
        raise Recusado('Versão ou id do comando inválidos.')
    if c.get('dispositivo') != meu_id:
        raise Recusado('Comando de outra máquina.')
    emitido, expira = c.get('emitido'), c.get('expira')
    if not isinstance(emitido, int) or not isinstance(expira, int) or isinstance(emitido, bool):
        raise Recusado('Validade inválida.')
    if expira - emitido > VALIDADE_MAX or expira <= emitido:
        raise Recusado('Validade longa demais.')
    if agora > expira + FOLGA_RELOGIO or agora < emitido - FOLGA_RELOGIO:
        raise Recusado('Comando vencido (ou relógio desta máquina errado).')
    if c['id'] in usados:
        raise Recusado('Comando repetido (já recebido antes).')
    if not isinstance(c.get('simulacao'), bool):
        raise Recusado('Campo simulacao inválido.')
    return {**c, 'parametros': validar(c.get('acao'), c.get('parametros'))}


def lembrar(usados, comando_id, expira, agora=None):
    """Marca o id como usado e esquece os que já venceram há mais de 1 h (vencidos são recusados de qualquer jeito)."""
    agora = time.time() if agora is None else agora
    usados[comando_id] = int(expira)
    for k in [k for k, v in usados.items() if v < agora - FOLGA_RELOGIO - 3600]:
        usados.pop(k, None)
    return usados


# ---------------------------------------------------------------- execução

class Execucao:
    """Roda UM comando já verificado. `reportar(id, dados)` manda o estado ao servidor (o agente cuida da fila de
    reenvio). `sistema`: windows.Windows ou o falso dos testes. `confirmar_rede(ip)` fala com o servidor saindo pelo
    IP novo e devolve True quando o servidor confirmou."""

    def __init__(self, agente, sistema, reportar, confirmar_rede, relogio=time.time, dormir=time.sleep):
        self.agente, self.sistema, self.reportar = agente, sistema, reportar
        self.confirmar_rede, self.relogio, self.dormir = confirmar_rede, relogio, dormir

    def rodar(self, c):
        cid, acao, p = c['id'], c['acao'], c['parametros']
        sim = c['simulacao'] or self.agente.modo_local == 'simulacao'
        log.info('Ação %s (%s)%s: %s', cid[:8], acao, ' [simulação]' if sim else '', p)
        if self.relogio() > c['expira'] + FOLGA_RELOGIO:  # esperou demais na fila do agente: não roda
            self.reportar(cid, {'situacao': 'recusada', 'resultado': 'Recusado: o comando venceu antes de rodar.'})
            return
        if self.reportar(cid, {'situacao': 'executando', 'simulado': sim,
                               'resultado': f'{NOMES[acao]}: começou na máquina.'}) is False:
            log.warning('Servidor recusou o início da ação %s: não roda.', cid[:8])
            return
        try:
            if sim:
                resultado, saida = self._simular(acao, p)
                self.reportar(cid, {'situacao': 'concluida', 'simulado': True, 'resultado': resultado, 'saida': saida})
                return
            getattr(self, f'_{acao}')(cid, p)
        except Exception as e:  # noqa: BLE001 (qualquer falha vira "falhou" com o motivo; o agente segue vivo)
            log.exception('Ação %s (%s) falhou', cid[:8], acao)
            self.reportar(cid, {'situacao': 'falhou', 'resultado': f'Falhou: {str(e)[:250]}'})

    def _simular(self, acao, p):
        o_que = {
            'inventario': 'mandaria o inventário completo agora',
            'spooler': 'pararia o spooler' + (', apagaria a fila' if p.get('limpar_fila') else '') + ' e ligaria de novo',
            'dhcp_renovar': 'rodaria ipconfig /renew', 'dns_limpar': 'rodaria ipconfig /flushdns',
            'gpupdate': 'rodaria gpupdate /force',
            'mensagem': 'mostraria a mensagem na tela de quem está logado',
            'diagnostico': 'coletaria rede, rotas, erros do Windows, discos, impressoras e o log do agente',
            'reiniciar': (f'avisaria com {p.get("aviso_min")} min (pode adiar {p.get("adiamentos")}x de '
                          f'{p.get("adiar_min")} min) e reiniciaria'),
            'rede_ip': (f'testaria conflito, guardaria a configuração atual de {p.get("adaptador") or p.get("mac")}, '
                        + ('voltaria para DHCP' if p.get('modo') == 'dhcp' else
                           f'aplicaria {p.get("ip")}/{p.get("prefixo")} gw {p.get("gateway")} DNS '
                           f'{", ".join(p.get("dns") or [])}')
                        + f' e voltaria sozinho se não confirmar em {p.get("prazo_s")} s'),
            'desinstalar': 'removeria o agente desta máquina',
        }[acao]
        return f'Simulação: {o_que}. Nada foi feito.', None

    # ---- cada ação (nomes = chaves do catálogo)

    def _inventario(self, cid, p):
        self.agente.proximo_inventario = 0
        self.reportar(cid, {'situacao': 'concluida', 'resultado': 'Inventário pedido: chega em instantes.'})

    def _concluir(self, cid, resultado, saida):
        self.reportar(cid, {'situacao': 'concluida', 'resultado': resultado, 'saida': (saida or '')[-4000:]})

    def _spooler(self, cid, p):
        self._concluir(cid, 'Serviço de impressão reiniciado' + (' e fila limpa.' if p['limpar_fila'] else '.'),
                       self.sistema.spooler(p['limpar_fila']))

    def _dhcp_renovar(self, cid, p):
        nomes = self.sistema.adaptadores_dhcp()
        if not nomes:  # ipconfig /renew "dá certo" sem renovar nada: dizer a verdade (e não avisar o colaborador)
            self.reportar(cid, {'situacao': 'falhou', 'resultado': 'Nada a renovar: nenhum adaptador conectado está '
                                                                     'em DHCP (todos com IP fixo ou desconectados).'})
            return
        self._concluir(cid, f'IP renovado no DHCP ({", ".join(nomes)[:120]}).', self.sistema.dhcp_renovar())

    def _dns_limpar(self, cid, p):
        self._concluir(cid, 'Cache de DNS limpo.', self.sistema.dns_limpar())

    def _gpupdate(self, cid, p):
        self._concluir(cid, 'Políticas reaplicadas.', self.sistema.gpupdate())

    def _mensagem(self, cid, p):
        r = self.sistema.mensagem(p['texto'])
        if r == 'sem_usuario':
            self.reportar(cid, {'situacao': 'falhou', 'resultado': 'Ninguém está usando a máquina agora: a mensagem '
                                                                     'não foi mostrada.'})
            return
        self._concluir(cid, 'Mensagem mostrada na tela.', None)

    def _diagnostico(self, cid, p):
        pacote = self.sistema.diagnostico(self.agente.arquivo_log())
        if len(pacote) > LIMITE_PACOTE:
            self.reportar(cid, {'situacao': 'falhou', 'resultado': f'Pacote de diagnóstico grande demais '
                                                                    f'({len(pacote) // 1024} KB; limite 3 MB).'})
            return
        self.reportar(cid, {'situacao': 'concluida', 'resultado': f'Pacote de diagnóstico coletado '
                                                                  f'({len(pacote) // 1024} KB).',
                            'pacote': base64.b64encode(pacote).decode('ascii')})

    def _reiniciar(self, cid, p):
        restantes = p['adiamentos']
        while True:
            if not self.agente.acoes_ligadas or not self.agente.acoes_local:
                self.reportar(cid, {'situacao': 'recusada', 'resultado': 'Recusado: as ações remotas foram '
                                                                          'desligadas antes de reiniciar.'})
                return
            pode_adiar = restantes > 0
            texto = (f'O TI vai reiniciar este computador em {p["aviso_min"]} minuto(s). Salve seu trabalho.\n\n'
                     + (f'Sim = reiniciar agora.\nNão = adiar {p["adiar_min"]} minutos (pode adiar mais {restantes} '
                        'vez(es)).' if pode_adiar else 'Clique em OK quando estiver pronto.'))
            r = self.sistema.mensagem(texto, p['aviso_min'] * 60, perguntar=pode_adiar)
            if r == 'nao' and pode_adiar:
                restantes -= 1
                volta = time.strftime('%H:%M', time.localtime(self.relogio() + p['adiar_min'] * 60))
                self.reportar(cid, {'situacao': 'adiada', 'resultado': f'Adiado por quem usa a máquina até {volta}.'})
                if self.agente.esperar(p['adiar_min'] * 60):
                    self._parou(cid)
                    return
                continue
            break
        # sem pergunta, a janela não espera (OK só fecha): o aviso de N minutos é cumprido aqui
        if not pode_adiar and r not in ('sem_usuario', 'sim') and self.agente.esperar(p['aviso_min'] * 60):
            self._parou(cid)
            return
        if not self.agente.acoes_ligadas or not self.agente.acoes_local:
            self.reportar(cid, {'situacao': 'recusada', 'resultado': 'Recusado: as ações remotas foram desligadas '
                                                                      'antes de reiniciar.'})
            return
        self.sistema.reiniciar(60)
        self._concluir(cid, 'Reiniciando: o Windows mostrou a contagem de 1 minuto.'
                       + (' Ninguém estava usando a máquina.' if r == 'sem_usuario' else ''), None)

    def _parou(self, cid):
        self.reportar(cid, {'situacao': 'falhou', 'resultado': 'O serviço do agente parou antes da hora de reiniciar: '
                                                               'nada foi reiniciado. Peça de novo.'})

    def _desinstalar(self, cid, p):
        self.sistema.desinstalar_preparar(self.agente.pastas.programa)  # se falhar aqui, vira "falhou" (sem revogar)
        self._concluir(cid, 'Desinstalando o agente: a máquina sai da lista e não aceita mais ações.', None)
        self.sistema.desinstalar_iniciar()

    def _rede_ip(self, cid, p):
        trocar_ip(self.agente.pastas, self.sistema, cid, p, self.reportar, self.confirmar_rede, self.relogio,
                  self.dormir)


# ---------------------------------------------------------------- troca de IP: confirme ou volta

def _caminho_pendente(pastas):
    return os.path.join(pastas.dados, 'rede_pendente.json')


def _cfg_volta(atual):
    if atual.get('dhcp'):
        return {'dhcp': True, 'dns_estatico': bool(atual.get('dns_estatico')), 'dns': atual.get('dns') or []}
    return {'dhcp': False, 'ip': atual.get('ip'), 'prefixo': atual.get('prefixo'), 'gateway': atual.get('gateway'),
            'dns': atual.get('dns') or []}


def _descr(cfg):
    if cfg.get('dhcp'):
        return 'DHCP'
    return f'{cfg.get("ip")}/{cfg.get("prefixo")} gw {cfg.get("gateway") or "—"}'


def trocar_ip(pastas, sistema, cid, p, reportar, confirmar, relogio=time.time, dormir=time.sleep):
    atual = sistema.rede_ler(p['mac'])
    if p['modo'] == 'fixo':
        conflito = sistema.rede_conflito(p['ip'], p['mac'])
        if conflito:
            reportar(cid, {'situacao': 'falhou', 'resultado': f'Não aplicado: {conflito}'})
            return
        nova = {'dhcp': False, 'ip': p['ip'], 'prefixo': p['prefixo'], 'gateway': p['gateway'], 'dns': p['dns']}
    else:
        nova = {'dhcp': True}
    volta = _cfg_volta(atual)
    if not volta['dhcp'] and not (volta.get('ip') and isinstance(volta.get('prefixo'), int)
                                  and 1 <= volta['prefixo'] <= 32):
        reportar(cid, {'situacao': 'falhou', 'resultado': 'Não aplicado: a configuração atual do adaptador está '
                                                          'incompleta (sem IP/máscara/DNS) e eu não saberia voltar.'})
        return
    gravar_json(_caminho_pendente(pastas), {'id': cid, 'mac': p['mac'], 'anterior': volta})
    log.warning('Troca de IP %s: %s -> %s (volta sozinho em %s s se não confirmar).', cid[:8], _descr(volta),
                _descr(nova), p['prazo_s'])
    try:
        sistema.rede_aplicar(p['mac'], nova)
    except Exception as e:  # noqa: BLE001 (falhou no meio: volta para a anterior)
        _voltar(pastas, sistema, cid, p, volta, reportar, f'erro ao aplicar ({str(e)[:150]})')
        return
    prazo_ate = relogio() + p['prazo_s']  # conta depois de aplicar: o PowerShell lento não come o prazo
    while relogio() < prazo_ate:
        novo_ip = p['ip']
        if p['modo'] == 'dhcp':
            try:
                novo_ip = (sistema.rede_ler(p['mac']) or {}).get('ip')
            except Exception:  # noqa: BLE001 (lendo de novo na próxima volta)
                novo_ip = None
            if not novo_ip or novo_ip.startswith('169.254.'):
                dormir(3)
                continue
        if confirmar(cid, novo_ip):
            try:
                os.remove(_caminho_pendente(pastas))  # confirmado: nada a desfazer
            except FileNotFoundError:
                pass
            log.info('Troca de IP %s confirmada pelo servidor (IP novo %s).', cid[:8], novo_ip)
            return
        dormir(5)
    _voltar(pastas, sistema, cid, p, volta, reportar, f'sem contato com o HelpDesk pelo IP novo em {p["prazo_s"]} s')


def _voltar(pastas, sistema, cid, p, volta, reportar, motivo):
    try:
        sistema.rede_aplicar(p['mac'], volta)
    except Exception as e:  # noqa: BLE001
        log.error('Troca de IP %s: NÃO consegui voltar (%s). Fica para a próxima vez que o agente subir.', cid[:8], e)
        reportar(cid, {'situacao': 'falhou', 'resultado': f'Falhou e não consegui voltar sozinho ({motivo}): '
                                                          f'{str(e)[:120]}. Verifique a máquina no local.'})
        return
    try:
        os.remove(_caminho_pendente(pastas))
    except FileNotFoundError:
        pass
    log.warning('Troca de IP %s revertida: %s.', cid[:8], motivo)
    reportar(cid, {'situacao': 'revertida', 'resultado': f'Revertida: {motivo}. Voltou para {_descr(volta)}.'})


def recuperar_rede(pastas, sistema, reportar):
    """Ao subir: se ficou uma troca de IP sem confirmação (agente caiu/reiniciou no meio), volta para a anterior.
    Sempre volta: o laço que confirmaria morreu junto com o processo anterior."""
    pend = ler_json(_caminho_pendente(pastas))
    if not pend or not isinstance(pend.get('anterior'), dict) or not RE_ID.fullmatch(str(pend.get('id') or '')):
        return False
    _voltar(pastas, sistema, pend['id'], {'mac': pend['mac']}, pend['anterior'], reportar,
            'o agente reiniciou no meio da troca')
    return True
