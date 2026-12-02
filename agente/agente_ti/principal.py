"""Laço do agente e linha de comando (AgenteTI.exe).

    AgenteTI.exe                     serviço (o WinSW chama assim): vida a cada ~1 min, inventário a cada N min
    AgenteTI.exe --console           igual, mostrando o log na tela (teste na máquina de desenvolvimento)
    AgenteTI.exe --uma-vez           registra (se preciso), manda vida + inventário e sai
    AgenteTI.exe --coletar           só mostra o JSON do inventário desta máquina (não envia nada)
    AgenteTI.exe --mostrar           id, servidor, impressão digital da chave do servidor, versão
    AgenteTI.exe --vigiar-atualizacao  (tarefa agendada) volta para a versão anterior se a nova não reportou
    --dados PASTA                          usa outra pasta de dados (teste sem administrador)
"""
import argparse
import json
import logging
import logging.handlers
import os
import queue
import random
import socket
import sys
import threading
import time
import zipfile

from . import VERSAO, acoes, atualizador, chave_publicacao, chaves, cliente, coletor, protocolo
from .config import ConfigErro, Pastas, carregar, gravar_json, ler_json

log = logging.getLogger('agente_ti')
SAIR_PARA_ATUALIZAR = 3   # código de saída: o WinSW reinicia o serviço (já na versão nova)
ESPERA_REVOGADO = 24 * 3600
ESPERA_MAX = 15 * 60
REPETIR_INVENTARIO = 5 * 60  # inventário que falhou (rede, coleta, recusa) tenta de novo em 5 min


class Agente:
    def __init__(self, pastas, cfg, privada, transporte=cliente.transporte_urllib, coletar=coletor.inventario,
                 vida=coletor.vida, relogio=time.time, chave_pub=None, sistema=None, executor=None,
                 transporte_origem=cliente.transporte_origem, dormir=time.sleep):
        self.pastas, self.cfg = pastas, cfg
        self.estado = ler_json(pastas.estado, {}) or {}
        self.cliente = cliente.Cliente(cfg['servidor'], cfg['chave_servidor'], privada, self.estado.get('id', ''),
                                       transporte, relogio)
        self.privada = privada
        self.coletar, self.ler_vida, self.relogio = coletar, vida, relogio
        self.chave_pub = chave_publicacao.PUBLICACAO if chave_pub is None else chave_pub
        self.sistema = sistema
        self.parar = threading.Event()
        self.intervalo_vida = 60
        self.intervalo_inventario = 240 * 60
        self.coletar_usuario = bool(self.estado.get('coletar_usuario'))
        self.proxima_vida = 0
        self.proximo_inventario = relogio() + random.uniform(5, 60)  # noqa: S311 (espalhar, não segurança)
        self.espera_erro = 60
        self.confirmado = False
        # ações remotas (fase 06)
        if executor is None:
            from .windows import Windows
            executor = Windows()
        self.executor, self.transporte_origem, self.dormir = executor, transporte_origem, dormir
        self.acoes_ligadas = False      # chave geral do servidor (vem em cada resposta assinada)
        self.buscar_comandos = False
        self.modo_local = 'simulacao' if str(cfg.get('modo') or '').lower() == 'simulacao' else None
        self.acoes_local = cfg.get('acoes', True) is not False  # "acoes": false no agente.json desliga nesta máquina
        self.fila = queue.Queue()
        self.a_reportar = []
        self.trava_reportar = threading.Lock()
        self.trabalhador = None

    # ---------------------------------------------------------------- estado

    def _salvar_estado(self):
        gravar_json(self.pastas.estado, self.estado)

    def recusar_versao(self, versao):
        self.estado.setdefault('recusadas', [])
        if versao not in self.estado['recusadas']:
            self.estado['recusadas'] = (self.estado['recusadas'] + [versao])[-20:]
        self._salvar_estado()

    @property
    def registrado(self):
        return bool(self.estado.get('id'))

    # ---------------------------------------------------------------- registro

    def registrar(self):
        codigo = self.cfg.get('codigo_registro')
        if not codigo:
            raise ConfigErro('Sem id e sem código de registro: rode o instalar.ps1 com -Codigo (gerado na área do TI).')
        resp = self.cliente.pedir('POST', '/api/agente/v1/registrar', {
            'codigo': codigo, 'chave_publica': protocolo.publica_em_b64(self.privada),
            'hostname': socket.gethostname()[:63], 'versao': VERSAO}, registro=True)
        self.estado['id'] = resp['id']
        self.estado['registrado_em'] = int(self.relogio())
        self._salvar_estado()
        self.cliente.dispositivo = resp['id']
        cfg_arquivo = ler_json(self.pastas.config, {}) or {}
        cfg_arquivo.pop('codigo_registro', None)  # usado: não fica guardado
        gravar_json(self.pastas.config, cfg_arquivo)
        self.cfg.pop('codigo_registro', None)
        log.info('Registrado no HelpDesk como %s.', resp['id'])
        self._aplicar_config(resp)

    # ---------------------------------------------------------------- ciclo

    def _aplicar_config(self, resp):
        self.intervalo_vida = max(30, min(int(resp.get('intervalo_vida_s') or 60), 600))
        self.intervalo_inventario = max(30, min(int(resp.get('intervalo_inventario_min') or 240), 24 * 60)) * 60
        info_acoes = resp.get('acoes')
        if isinstance(info_acoes, dict):
            self.acoes_ligadas = bool(info_acoes.get('ligadas'))
            self.buscar_comandos = self.buscar_comandos or bool(info_acoes.get('pendentes'))
        usuario = bool(resp.get('coletar_usuario'))
        if usuario != self.coletar_usuario:
            self.coletar_usuario = self.estado['coletar_usuario'] = usuario
            self._salvar_estado()

    def _depois_de_ok(self, resp):
        self._aplicar_config(resp)
        self.espera_erro = 60
        if not self.confirmado:
            self.confirmado = True
            atualizador.confirmar(self.pastas, VERSAO, self.sistema)
        info = resp.get('atualizacao')
        if atualizador.deve_atualizar(info, VERSAO, self.estado.get('recusadas', [])):
            try:
                if atualizador.aplicar(info, self.cliente, self.pastas, self.chave_pub, VERSAO, self.sistema):
                    return SAIR_PARA_ATUALIZAR
            except atualizador.Recusada as e:
                log.error('Atualização para %s recusada: %s', info.get('versao'), e)
                self.recusar_versao(str(info.get('versao')))
            except (OSError, zipfile.BadZipFile) as e:  # disco cheio, sem permissão, mklink: não derruba o agente
                log.exception('Atualização para %s falhou nesta máquina: %s', info.get('versao'), e)
                self.recusar_versao(str(info.get('versao')))
        return None

    def mandar_vida(self):
        dados = {**self.ler_vida(), 'versao': VERSAO}
        return self._depois_de_ok(self.cliente.pedir('POST', '/api/agente/v1/vida', dados))

    def mandar_inventario(self):
        dados = {**self.coletar(self.coletar_usuario), 'versao': VERSAO}
        return self._depois_de_ok(self.cliente.pedir('POST', '/api/agente/v1/inventario', dados))

    def passo(self):
        """Uma volta do laço. -> (SAIR_PARA_ATUALIZAR ou None, segundos até a próxima volta)."""
        agora = self.relogio()
        inventario = False
        try:
            if not self.registrado:
                self.registrar()
            if agora >= self.proximo_inventario:
                inventario = True
                self.proxima_vida = agora + self.intervalo_vida
                if self.mandar_inventario() == SAIR_PARA_ATUALIZAR:
                    return SAIR_PARA_ATUALIZAR, 0
                # só agenda o próximo depois que este chegou: falha tenta de novo em minutos, não em 4 h
                self.proximo_inventario = agora + self.intervalo_inventario * random.uniform(0.9, 1.1)  # noqa: S311
            elif agora >= self.proxima_vida:
                self.proxima_vida = agora + self.intervalo_vida + random.uniform(-5, 5)  # noqa: S311
                if self.mandar_vida() == SAIR_PARA_ATUALIZAR:
                    return SAIR_PARA_ATUALIZAR, 0
            self.enviar_pendentes()
            if self.buscar_comandos:
                self.buscar_comandos = False
                self.pegar_comandos()
        except cliente.Recusado as e:
            espera = self._espera_recusa(e)
            if inventario:
                self.proximo_inventario = agora + max(espera, REPETIR_INVENTARIO)
            return None, espera
        except (cliente.ErroRede, coletor.ErroColeta) as e:
            oque = 'Coleta do inventário falhou' if isinstance(e, coletor.ErroColeta) else 'Sem contato com o HelpDesk'
            log.warning('%s (%s). Nova tentativa em %s s.', oque, e, self.espera_erro)
            espera, self.espera_erro = self.espera_erro, min(self.espera_erro * 2, ESPERA_MAX)
            if inventario:
                self.proximo_inventario = agora + max(espera, REPETIR_INVENTARIO)
            return None, espera
        return None, max(1.0, min(self.proxima_vida, self.proximo_inventario) - self.relogio())

    def _espera_recusa(self, e):
        if e.codigo == 'revogado':
            log.error('Esta máquina foi revogada na área do TI. O agente não manda mais nada; tenta de novo em 24 h.')
            return ESPERA_REVOGADO
        if e.codigo == 'desligado':
            return e.retry_after or 3600
        if e.codigo == 'relogio':
            log.error('Relógio desta máquina está errado (mais de 5 min de diferença). Acerte a hora do Windows.')
            return 300
        if e.codigo == 'codigo':
            log.error('Código de registro recusado: %s', e.mensagem)
            return 3600
        log.warning('Pedido recusado: %s', e)
        return 120

    # ---------------------------------------------------------------- ações remotas (fase 06)

    def arquivo_log(self):
        return os.path.join(self.pastas.logs, 'agente.log')

    def esperar(self, segundos):
        """Espera interrompível (reinício adiado). -> True se o serviço está parando."""
        return self.parar.wait(segundos)

    def pegar_comandos(self):
        resp = self.cliente.pedir('GET', '/api/agente/v1/comandos')
        self.acoes_ligadas = bool(resp.get('acoes_ligadas'))
        for envelope in (resp.get('comandos') or [])[:10]:
            self.receber_comando(envelope)

    def receber_comando(self, envelope):
        """Confere tudo (acoes.verificar), marca o id como usado ANTES de rodar e põe na fila do trabalhador."""
        usados = self.estado.setdefault('comandos', {})
        try:
            if not self.acoes_local:
                raise acoes.Recusado('Ações remotas desligadas nesta máquina (agente.json).')
            if not self.acoes_ligadas:
                raise acoes.Recusado('A chave geral das ações remotas está desligada no servidor.')
            c = acoes.verificar(envelope, self.cfg['chave_servidor'], self.estado.get('id'), usados, self.relogio())
        except acoes.Recusado as e:
            bruto = envelope.get('comando') if isinstance(envelope, dict) else None
            cid = str(bruto.get('id') or '') if isinstance(bruto, dict) else ''
            log.warning('Comando %s recusado: %s', cid[:8] or '?', e)
            if acoes.RE_ID.fullmatch(cid) and cid not in usados:
                self.reportar(cid, {'situacao': 'recusada', 'resultado': f'Recusado pela máquina: {e}'})
            return None
        acoes.lembrar(usados, c['id'], c['expira'], self.relogio())
        self._salvar_estado()
        self.fila.put(c)
        if self.trabalhador is not None and not self.trabalhador.is_alive():
            self._iniciar_trabalhador()
        return c

    def reportar(self, cid, dados):
        """Manda o estado da ação. Sem rede: guarda e tenta de novo na próxima volta do laço (-> None).
        Recusado pelo servidor (ex.: ação já expirada ou cancelada) -> False; aceito -> True."""
        try:
            self.cliente.pedir('POST', f'/api/agente/v1/comandos/{cid}/estado', dados)
        except cliente.ErroRede as e:
            log.warning('Estado da ação %s fica para depois (%s).', cid[:8], e)
            with self.trava_reportar:
                self.a_reportar.append((cid, dados))
            return None
        except cliente.Recusado as e:
            log.warning('Servidor recusou o estado da ação %s: %s', cid[:8], e)
            return False
        return True

    def enviar_pendentes(self):
        with self.trava_reportar:
            pendentes, self.a_reportar = self.a_reportar, []
        for i, (cid, dados) in enumerate(pendentes):
            try:
                self.cliente.pedir('POST', f'/api/agente/v1/comandos/{cid}/estado', dados)
            except cliente.ErroRede:
                with self.trava_reportar:
                    self.a_reportar = pendentes[i:] + self.a_reportar
                raise
            except cliente.Recusado as e:
                log.warning('Servidor recusou o estado da ação %s: %s', cid[:8], e)

    def confirmar_rede(self, cid, ip):
        """Fala com o servidor SAINDO pelo IP novo. -> True quando o servidor confirmou a troca."""
        c = cliente.Cliente(self.cfg['servidor'], self.cfg['chave_servidor'], self.privada, self.estado.get('id'),
                            self.transporte_origem(ip), self.relogio)
        try:
            return bool(c.pedir('POST', f'/api/agente/v1/comandos/{cid}/estado',
                                {'situacao': 'aplicado', 'ip': ip}).get('confirmado'))
        except (cliente.ErroRede, cliente.Recusado) as e:
            log.info('Ainda sem confirmação pelo IP novo %s (%s).', ip, e)
            return False

    def _rodar_um(self, c):
        if not self.acoes_ligadas or not self.acoes_local:  # a chave geral pode ter desligado enquanto esperava
            self.reportar(c['id'], {'situacao': 'recusada', 'resultado': 'Recusado: ações desligadas antes de rodar.'})
            return
        acoes.Execucao(self, self.executor, self.reportar, self.confirmar_rede, self.relogio, self.dormir).rodar(c)

    def processar_fila(self):
        """Roda o que estiver na fila, um por vez (testes e --uma-vez; no serviço quem faz é o trabalhador)."""
        while True:
            try:
                c = self.fila.get_nowait()
            except queue.Empty:
                return
            self._rodar_um(c)

    def _trabalhar(self):
        while not self.parar.is_set():
            try:
                c = self.fila.get(timeout=5)
            except queue.Empty:
                continue
            self._rodar_um(c)

    def _iniciar_trabalhador(self):
        self.trabalhador = threading.Thread(target=self._trabalhar, name='acoes', daemon=True)
        self.trabalhador.start()

    def recuperar(self):
        """Ao subir: desfaz troca de IP que ficou no meio (o agente caiu antes de confirmar)."""
        try:
            if acoes.recuperar_rede(self.pastas, self.executor, self.reportar):
                log.warning('Troca de IP interrompida desfeita ao iniciar.')
        except Exception:  # noqa: BLE001 (não impede o agente de subir)
            log.exception('Falha ao desfazer troca de IP interrompida')

    def rodar(self):
        log.info('Agente %s iniciado (servidor %s).', VERSAO, self.cfg['servidor'])
        self.recuperar()
        self._iniciar_trabalhador()
        while not self.parar.is_set():
            sair, espera = self.passo()
            if sair == SAIR_PARA_ATUALIZAR:
                return SAIR_PARA_ATUALIZAR
            self.parar.wait(espera)
        return 0


# ---------------------------------------------------------------- linha de comando

def _log(pastas, console):
    os.makedirs(pastas.logs, exist_ok=True)
    arquivo = logging.handlers.RotatingFileHandler(os.path.join(pastas.logs, 'agente.log'), maxBytes=1024 * 1024,
                                                   backupCount=5, encoding='utf-8')
    handlers = [arquivo] + ([logging.StreamHandler()] if console else [])
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s', handlers=handlers)


def main(argv=None):
    p = argparse.ArgumentParser(prog='AgenteTI', description='Agente de inventário do HelpDesk TI')
    p.add_argument('--console', action='store_true')
    p.add_argument('--uma-vez', action='store_true')
    p.add_argument('--coletar', action='store_true')
    p.add_argument('--mostrar', action='store_true')
    p.add_argument('--vigiar-atualizacao', action='store_true')
    p.add_argument('--dados', help='pasta de dados (padrão: C:\\ProgramData\\AgenteTI)')
    a = p.parse_args(argv)
    pastas = Pastas(dados=a.dados) if a.dados else Pastas()

    if a.coletar:
        sys.stdout.reconfigure(encoding='utf-8')
        print(json.dumps(coletor.inventario(coletar_usuario=False), ensure_ascii=False, indent=2))
        return 0
    _log(pastas, a.console or a.uma_vez or a.mostrar)
    if a.vigiar_atualizacao:
        estado = ler_json(pastas.estado, {}) or {}

        def salvar(versao):
            estado.setdefault('recusadas', []).append(versao)
            gravar_json(pastas.estado, estado)
        log.info('Vigia da atualização: %s', atualizador.vigiar(pastas, salvar))
        return 0
    try:
        cfg = carregar(pastas)
    except ConfigErro as e:
        log.error('%s', e)
        return 2
    privada, criada = chaves.carregar_ou_criar(pastas.chave)
    if criada:
        log.info('Chave nova desta máquina criada (protegida pela DPAPI).')
    agente = Agente(pastas, cfg, privada)
    if a.mostrar:
        print(f'Versão: {VERSAO}\nServidor: {cfg["servidor"]}\nId: {agente.estado.get("id") or "(não registrado)"}\n'
              f'Chave do servidor: {protocolo.impressao_digital(cfg["chave_servidor"])}\n'
              f'Chave desta máquina: {protocolo.impressao_digital(protocolo.publica_em_b64(privada))}\n'
              f'Atualização automática: {"ligada" if chave_publicacao.PUBLICACAO else "DESLIGADA (sem chave de publicação)"}')
        return 0
    if a.uma_vez:
        agente.recuperar()
        agente.proximo_inventario = 0
        for _ in range(2):  # inventário e depois vida
            sair, espera = agente.passo()
            if sair:
                return sair
            agente.processar_fila()
            if espera >= 300:  # recusado (revogado, relógio, código...) ou sem rede: o log já diz o motivo
                return 1
            agente.proxima_vida = 0
        return 0 if agente.registrado else 1
    try:
        return agente.rodar()
    except KeyboardInterrupt:  # WinSW pede para parar (Ctrl+C) ou o técnico apertou Ctrl+C no --console
        log.info('Agente parado.')
        return 0
