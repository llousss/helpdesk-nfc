"""Atualização do próprio agente: o ponto mais perigoso (um atualizador sem assinatura vira execução remota de código
em todas as máquinas). Regras:

1. só instala pacote cujo manifesto (produto, versão, SHA-256, tamanho) foi assinado pela chave de PUBLICAÇÃO
   embutida neste executável (chave_publicacao.py); a chave do servidor não basta;
2. só versão MAIOR que a atual e que não tenha sido recusada antes (sem downgrade para versão vulnerável);
3. confere tamanho e SHA-256 do que baixou, extrai sem deixar caminho escapar da pasta (zip slip);
4. troca de forma atômica (junção `atual` -> versoes\\<nova>) e agenda um VIGIA rodando a versão ANTIGA: se a nova
   não reportar ao servidor em PRAZO_MIN minutos, o vigia volta a junção para a anterior e reinicia o serviço.
"""
import hashlib
import logging
import os
import shutil
import subprocess
import time
import zipfile

from . import NOME_SERVICO, VERSAO, protocolo
from .config import gravar_json, ler_json

log = logging.getLogger(__name__)
PRODUTO = 'agente-ti'
EXECUTAVEL = 'AgenteTI.exe'
PRAZO_MIN = 15
TAREFA_VIGIA = 'AgenteTI-Vigia'
LIMITE_PACOTE = 150 * 1024 * 1024


class Recusada(Exception):
    """Atualização recusada (assinatura, hash, versão...). Não tenta de novo esta versão."""


class Sistema:
    """O que mexe no Windows (trocado por um falso nos testes)."""

    def _rodar(self, *args):
        return subprocess.run(list(args), capture_output=True, timeout=60, creationflags=0x08000000,  # noqa: S603
                              check=False)  # comandos fixos do Windows, sem entrada de rede

    def apontar(self, juncao, destino):
        """Junção `atual` -> pasta da versão. Remover a junção não apaga o destino (os.rmdir só tira o link)."""
        if os.path.lexists(juncao):
            os.rmdir(juncao)
        r = self._rodar('cmd.exe', '/c', 'mklink', '/J', juncao, destino)
        if r.returncode != 0:
            raise OSError(f'mklink falhou: {r.stderr!r}')

    def destino(self, juncao):
        if not os.path.isdir(juncao):  # realpath não falha com caminho inexistente: conferir antes
            return None
        try:
            return os.path.realpath(juncao)
        except OSError:
            return None

    def agendar_vigia(self, exe_antigo):
        """Tarefa a cada 5 min como SYSTEM rodando a versão ANTIGA com --vigiar-atualizacao (sem data: evita o
        formato de data do Windows em português). O próprio vigia apaga a tarefa quando termina."""
        self._rodar('schtasks.exe', '/Create', '/F', '/TN', TAREFA_VIGIA, '/RU', 'SYSTEM', '/SC', 'MINUTE', '/MO', '5',
                    '/TR', f'"{exe_antigo}" --vigiar-atualizacao')

    def remover_vigia(self):
        self._rodar('schtasks.exe', '/Delete', '/F', '/TN', TAREFA_VIGIA)

    def reiniciar_servico(self):
        self._rodar('sc.exe', 'stop', NOME_SERVICO)
        time.sleep(10)
        self._rodar('sc.exe', 'start', NOME_SERVICO)


def deve_atualizar(info, versao_atual, recusadas):
    if not info or not isinstance(info, dict):
        return False
    v = str(info.get('versao') or '')
    return v not in recusadas and protocolo.versao_tupla(v) > protocolo.versao_tupla(versao_atual)


def conferir(info, chave_publicacao, versao_atual):
    """Confere o manifesto assinado. -> manifesto. Levanta Recusada."""
    if not chave_publicacao:
        raise Recusada('Este agente não tem chave de publicação embutida: atualização automática desligada.')
    manifesto, assinatura = info.get('manifesto'), info.get('assinatura')
    if not isinstance(manifesto, dict) or set(manifesto) != {'produto', 'versao', 'sha256', 'tamanho'}:
        raise Recusada('Manifesto em formato inválido.')
    if not protocolo.confere(chave_publicacao, protocolo.texto_manifesto(manifesto), assinatura):
        raise Recusada('Assinatura de publicação inválida: pacote recusado.')
    if manifesto['produto'] != PRODUTO or manifesto['versao'] != info.get('versao'):
        raise Recusada('Manifesto não confere com a versão anunciada.')
    if protocolo.versao_tupla(manifesto['versao']) <= protocolo.versao_tupla(versao_atual):
        raise Recusada('Versão não é mais nova que a instalada.')
    if not isinstance(manifesto['tamanho'], int) or not 0 < manifesto['tamanho'] <= LIMITE_PACOTE:
        raise Recusada('Tamanho do pacote inválido.')
    return manifesto


def _gravador(caminho, manifesto):
    def gravar(resp):
        h, total = hashlib.sha256(), 0
        with open(caminho, 'wb') as f:
            while bloco := resp.read(1024 * 1024):
                total += len(bloco)
                if total > manifesto['tamanho']:
                    raise Recusada('Pacote baixado maior que o assinado.')
                h.update(bloco)
                f.write(bloco)
        if total != manifesto['tamanho'] or h.hexdigest() != manifesto['sha256']:
            raise Recusada('Pacote baixado não confere com o assinado (SHA-256/tamanho).')
        return caminho
    return gravar


def extrair(zip_caminho, pasta_destino):
    temp = pasta_destino + '.extraindo'
    shutil.rmtree(temp, ignore_errors=True)
    os.makedirs(temp)
    base = os.path.realpath(temp)
    with zipfile.ZipFile(zip_caminho) as z:
        for item in z.infolist():
            alvo = os.path.realpath(os.path.join(temp, item.filename))
            if not alvo.startswith(base + os.sep) and alvo != base:
                raise Recusada(f'Caminho inválido no pacote: {item.filename!r}')
        z.extractall(temp)
    if not os.path.isfile(os.path.join(temp, EXECUTAVEL)):
        shutil.rmtree(temp, ignore_errors=True)
        raise Recusada(f'Pacote sem {EXECUTAVEL}.')
    shutil.rmtree(pasta_destino, ignore_errors=True)
    os.replace(temp, pasta_destino)


def aplicar(info, cliente, pastas, chave_publicacao, versao_atual=VERSAO, sistema=None):
    """Baixa, confere, extrai e troca. True = trocou (o processo deve sair para o WinSW subir a versão nova)."""
    sistema = sistema or Sistema()
    manifesto = conferir(info, chave_publicacao, versao_atual)
    nova = manifesto['versao']
    os.makedirs(pastas.versoes, exist_ok=True)
    zip_temp = os.path.join(pastas.dados, f'baixando-{nova}.zip')
    try:
        cliente.baixar(info.get('caminho') or f'/api/agente/v1/atualizacao/{nova}', _gravador(zip_temp, manifesto))
        pasta_nova = os.path.join(pastas.versoes, nova)
        extrair(zip_temp, pasta_nova)
    finally:
        if os.path.exists(zip_temp):
            os.remove(zip_temp)
    anterior = sistema.destino(pastas.atual) or os.path.join(pastas.versoes, versao_atual)
    gravar_json(pastas.atualizacao, {'anterior': anterior, 'anterior_versao': versao_atual, 'nova': nova,
                                     'trocado_em': time.time(), 'prazo_min': PRAZO_MIN, 'confirmado': False})
    sistema.agendar_vigia(os.path.join(anterior, EXECUTAVEL))
    sistema.apontar(pastas.atual, pasta_nova)
    log.info('Agente %s -> %s: trocado; o vigia confere em até %s min.', versao_atual, nova, PRAZO_MIN)
    return True


def confirmar(pastas, versao_atual=VERSAO, sistema=None):
    """A versão nova falou com o servidor: confirma a troca e tira o vigia. Apaga versões antigas (fica a anterior)."""
    a = ler_json(pastas.atualizacao)
    if not a or a.get('confirmado') or a.get('nova') != versao_atual:
        return False
    sistema = sistema or Sistema()
    a['confirmado'] = True
    gravar_json(pastas.atualizacao, a)
    sistema.remover_vigia()
    manter = {versao_atual, os.path.basename(a.get('anterior') or '')}
    for nome in os.listdir(pastas.versoes) if os.path.isdir(pastas.versoes) else ():
        if nome not in manter and not nome.endswith('.extraindo'):
            shutil.rmtree(os.path.join(pastas.versoes, nome), ignore_errors=True)
    log.info('Atualização para %s confirmada.', versao_atual)
    return True


def vigiar(pastas, estado_salvar, agora=None, sistema=None):
    """Roda pela tarefa agendada, com a versão ANTIGA. -> 'confirmada' | 'esperando' | 'voltou' | 'nada'."""
    sistema = sistema or Sistema()
    a = ler_json(pastas.atualizacao)
    if not a:
        sistema.remover_vigia()
        return 'nada'
    if a.get('confirmado'):
        sistema.remover_vigia()
        return 'confirmada'
    agora = agora if agora is not None else time.time()
    if agora - a['trocado_em'] < a.get('prazo_min', PRAZO_MIN) * 60:
        return 'esperando'
    anterior = os.path.realpath(str(a.get('anterior') or ''))
    base = os.path.realpath(pastas.versoes)
    if os.path.dirname(anterior) != base or not os.path.isfile(os.path.join(anterior, EXECUTAVEL)):
        log.error('atualizacao.json aponta para fora de %s (%r): não volto para lá.', base, a.get('anterior'))
        sistema.remover_vigia()
        return 'invalido'
    log.error('Versão %s não reportou em %s min: voltando para %s.', a['nova'], a.get('prazo_min'), anterior)
    sistema.apontar(pastas.atual, anterior)
    estado_salvar(a['nova'])  # vira "recusada": não tenta de novo esta versão
    a['confirmado'] = True
    a['voltou'] = True
    gravar_json(pastas.atualizacao, a)
    sistema.remover_vigia()
    sistema.reiniciar_servico()
    return 'voltou'
